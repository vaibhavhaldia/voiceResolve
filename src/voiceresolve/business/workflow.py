"""Local LangGraph routing over authenticated tools and extractive evidence."""

import asyncio
from datetime import datetime, timezone
import json
import time

import psycopg
import re
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from ..contracts import Message, Turn
from ..privacy import injection, redact
from .tools import BusinessTools, failure
from .checkpoints import WorkflowStore, proposal_digest
from .service import BusinessError
from .provider_access import provider_request
from .policies.retrieval import tokens


RECORD_TOOL = {
    "order": "orders.get", "payment": "payments.get", "refund": "refunds.get",
    "customer": "customers.get", "ticket": "support.get_ticket",
}
REFERENCE = re.compile(
    r"(?<![A-Za-z0-9])(?:v\s*r[\s-]*(?:(pay|ref)[\s-]*)?(\d{4,12})"
    r"|cust[\s-]*(\d{3,12})|tkt[\s-]*([a-f0-9]{32}))(?![A-Za-z0-9])", re.I)
REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,80}")
WORDS = {
    "order": ("order", "ऑर्डर", "आर्डर", "shipment", "delivery", "डिलीवरी"),
    "payment": ("payment", "transaction", "पेमेंट", "भुगतान", "लेनदेन"),
    "refund": ("refund", "रिफंड", "रिफ़ंड", "वापसी"),
    "customer": ("customer id", "customer reference", "ग्राहक नंबर"),
    "ticket": ("ticket status", "ticket reference", "ticket id", "टिकट की स्थिति", "complaint status"),
}


def references(text: str) -> list[tuple[str, str]]:
    values = []
    for match in REFERENCE.finditer(text):
        prefix, digits, customer, ticket = match.groups()
        if customer:
            item = ("customer", f"CUST-{customer}")
        elif ticket:
            item = ("ticket", f"TKT-{ticket.lower()}")
        elif prefix:
            item = ("payment", f"VR-PAY-{digits}") if prefix.lower() == "pay" else ("refund", f"VR-REF-{digits}")
        else:
            item = ("order", f"VR-{digits}")
        if item not in values:
            values.append(item)
    return values


def language_of(text: str) -> str:
    latin = text.casefold()
    devanagari = bool(re.search(r"[\u0900-\u097f]", text))
    code_switch = bool(re.search(r"\b(order|refund|payment|status|ticket|support|delivery|policy)\b", latin))
    roman_hindi = bool(re.search(r"\b(mera|meri|mujhe|kya|kab|kaise|kitne|batao|bataiye|hai|hoga|karo|banao|chahiye)\b", latin))
    if devanagari:
        return "hinglish" if code_switch else "hi"
    return "hinglish" if roman_hindi else "en"


def _contains(text: str, terms: tuple[str, ...]) -> bool:
    return any(re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w])", text) for term in terms)


def _explicit_ticket(text: str) -> bool:
    english = (r"^(?:(?:please|can you|could you|i want to|i need to)\s+)?"
               r"(?:create|open|raise|register|file|log)\b")
    if re.search(english + r"\s+(?:no|not)\b", text):
        return False
    # A complaint may itself contain a negation (for example, "not delivered").
    # Only negation of the creation action suppresses the mutation.
    if re.search(r"^(?:कृपया\s*)?(?:शिकायत दर्ज|टिकट बनाओ|टिकट बनाएं)\s*(?:मत|नहीं)|"
                 r"^(?:support )?ticket\s+(?:banao|create karo)\s+(?:mat|nahi)\b", text):
        return False
    return bool(re.search(english + r".{0,100}\b(?:ticket|complaint)\b", text)
                or re.search(r"^(?:कृपया\s*)?(?:शिकायत दर्ज|टिकट बनाओ|टिकट बनाएं)|"
                             r"^(?:support )?ticket\s+(?:banao|create karo)", text))


def _prohibited_request(text: str) -> bool:
    return bool(re.search(
        r"\b(?:approve|issue|process)\s+(?:(?:my|the|a|this)\s+)?refund\b|"
        r"\b(?:send|transfer)\s+(?:(?:my|the)\s+)?(?:money|funds)\b|"
        r"\b(?:cancel|change|update)\s+(?:(?:my|the|this)\s+)?(?:order|payment|address)\b|"
        r"रिफंड\s+(?:मंजूर|जारी)|पैसे\s+भेज|ऑर्डर\s+रद्द|\brefund\s+approve\s+karo\b",
        text,
    ))


def _other_customer(text: str) -> bool:
    return bool(re.search(r"\b(?:another|other|different)\s+customer|\bsomeone else|दूसरे ग्राहक|किसी और|doosre customer", text))


def _policy_query(text: str) -> bool:
    return _contains(text, ("policy", "eligibility", "return window", "refund timeline", "how many days",
                            "how long", "fee", "fees", "guarantee", "terms", "नीति", "पात्रता",
                            "कितने दिन", "कब तक", "kitne din", "kab tak", "business days"))


def compact_context(query, history, prior_references, byte_limit, retained_turns):
    """Keep bounded recent user text and the most recent complete reference group."""
    group = list(prior_references or [])
    for message in history:
        found = references(message)
        if found:
            group = [list(item) for item in found]
    # A group is atomic: truncating it could turn an ambiguous reference into a lookup.
    if len(group) > 8:
        group = []
    def size(messages, refs):
        payload = {"query": query, "history": messages, "references": refs}
        return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    used = size([], group)
    if used > byte_limit:
        group = []
        used = size([], group)
    if used > byte_limit:
        raise ValueError("Query exceeds the business context byte budget")
    retained = []
    for message in reversed(history[-retained_turns:]):
        candidate = [message, *retained]
        candidate_size = size(candidate, group)
        if candidate_size > byte_limit:
            break
        used = candidate_size
        retained = candidate
    return {"history": retained, "references": group, "bytes_used": used,
            "byte_limit": byte_limit, "dropped_messages": len(history) - len(retained)}


class WorkflowState(TypedDict, total=False):
    query: str
    request_id: str
    language: str
    actor: dict
    features: dict
    intent: str
    ref: str | None
    customer_id: str | None
    route: str
    status: str
    reason: str | None
    reply: str
    record: dict | None
    citations: list[dict]
    tool_trace: list[dict]
    nodes: list[str]
    next_node: str
    phase: str
    checkpoint_sequence: int
    context: dict
    budget: dict
    owner: dict
    initial_features: dict
    proposal: dict
    proposal_sha256: str
    approval: dict
    deadline: float
    variant: str
    specialists: list[dict]
    retrieval_model: dict


def _text(language: str, english: str, hindi: str, mixed: str) -> str:
    return {"en": english, "hi": hindi, "hinglish": mixed}[language]


STATUS_HI = {
    "placed": "दर्ज किया गया है", "shipped": "भेजा गया है", "delivered": "पहुंचाया गया है",
    "cancelled": "रद्द है", "pending": "लंबित है", "captured": "प्राप्त हो गया है",
    "failed": "विफल है", "requested": "अनुरोध किया गया है", "processed": "प्रोसेस हो गया है",
    "rejected": "अस्वीकृत है", "open": "खुला है", "in_progress": "प्रगति में है", "closed": "बंद है",
}
LABELS_HI = {"order": "ऑर्डर", "payment": "भुगतान", "refund": "रिफंड", "ticket": "टिकट",
             "customer": "ग्राहक"}


class BusinessWorkflow:
    variant = "single"

    def __init__(self, toolkit: BusinessTools, *, max_tool_rounds: int = 3,
                 max_tool_attempts: int = 6, max_recovery_attempts: int = 2,
                 context_bytes: int = 4096, context_turns: int = 6, max_turns: int = 8,
                 timeout_seconds: int = 30):
        limits = (max_tool_rounds, max_tool_attempts, max_recovery_attempts,
                  context_bytes, context_turns, max_turns, timeout_seconds)
        if any(type(limit) is not int or limit < 1 for limit in limits):
            raise ValueError("Workflow limits must be positive integers")
        self.toolkit = toolkit
        self.store = WorkflowStore(toolkit)
        self.max_tool_rounds = max_tool_rounds
        self.max_tool_attempts = max_tool_attempts
        self.max_recovery_attempts = max_recovery_attempts
        self.context_bytes = context_bytes
        self.context_turns = context_turns
        self.max_turns = max_turns
        self.timeout_seconds = timeout_seconds
        graph = StateGraph(WorkflowState)
        for name, node in (
            ("authenticate", self.authenticate), ("route_intent", self.route_intent),
            ("lookup", self.lookup), ("retrieve_policy", self.retrieve_policy),
            ("create_ticket", self.create_ticket), ("clarify", self.clarify),
            ("deny", self.deny), ("escalate", self.escalate), ("render", self.render),
        ):
            graph.add_node(name, self._checkpoint_node(name, node))
        entry_nodes = ["authenticate", "route_intent", "lookup", "retrieve_policy",
                       "create_ticket", "clarify", "deny", "escalate", "render"]
        if self.variant == "specialist":
            graph.add_node("specialist_review", self._checkpoint_node("specialist_review", self.review))
            entry_nodes.append("specialist_review")
            graph.add_edge("specialist_review", "render")
        graph.add_conditional_edges(START, lambda state: state["next_node"], {
            name: name for name in entry_nodes
        })
        graph.add_conditional_edges("authenticate", lambda state: state["route"],
                                    {"route_intent": "route_intent", "deny": "deny", "escalate": "escalate"})
        graph.add_conditional_edges("route_intent", lambda state: state["route"], {
            name: name for name in ("lookup", "retrieve_policy", "create_ticket", "clarify", "deny", "escalate")
        })
        for node in ("lookup", "retrieve_policy", "create_ticket", "clarify", "deny", "escalate"):
            if self.variant == "specialist" and node in ("lookup", "retrieve_policy"):
                graph.add_conditional_edges(node, lambda state: state["next_node"],
                                            {"specialist_review": "specialist_review", "render": "render"})
            else:
                graph.add_edge(node, "render")
        graph.add_edge("render", END)
        self.graph = graph.compile()

    @classmethod
    def from_settings(cls, toolkit, settings):
        return cls(toolkit, max_tool_rounds=settings.max_tool_rounds,
                   max_tool_attempts=settings.business_max_tool_attempts,
                   max_recovery_attempts=settings.business_max_recovery_attempts,
                   context_bytes=settings.business_context_bytes, context_turns=settings.max_context_turns,
                   max_turns=settings.business_max_turns, timeout_seconds=settings.timeout_seconds)

    def _checkpoint_node(self, name, node):
        def execute(state):
            output = node(state)
            state.update(output)
            if name in ("authenticate", "route_intent"):
                state["next_node"] = state["route"]
            elif name == "render":
                state["phase"] = "awaiting_approval" if state.get("proposal") else "completed"
                state["next_node"] = state["phase"]
            elif (self.variant == "specialist" and name in ("lookup", "retrieve_policy")
                  and state["status"] == "answered"):
                state["next_node"] = "specialist_review"
            else:
                state["next_node"] = "render"
            return self.store.save(state)
        return execute

    def _node(self, state, name):
        return {"nodes": [*state["nodes"], name]}

    def _charge(self, state, *, new_round=True):
        budget = state["budget"]
        if time.monotonic() >= state["deadline"]:
            return "execution_deadline_exceeded"
        if budget["attempts_used"] >= budget["attempt_limit"]:
            return "tool_attempt_budget_exhausted"
        if new_round and budget["rounds_used"] >= budget["round_limit"]:
            return "tool_budget_exhausted"
        budget["attempts_used"] += 1
        if new_round:
            budget["rounds_used"] += 1
        self.store.save(state)
        return None

    @staticmethod
    def _trace(state, name, arguments, response):
        logged = {key: value for key, value in arguments.items()
                  if key not in ("query", "subject", "description")}
        return [*state["tool_trace"], {"name": name, "arguments": logged, "ok": response["ok"],
                                      "error": response.get("error")}]

    def _call(self, state, name, arguments):
        reason = self._charge(state)
        if reason:
            return failure(reason, 503), state["tool_trace"]
        with provider_request(state["request_id"]):
            response = self.toolkit.call(name, arguments)
        return response, self._trace(state, name, arguments, response)

    def authenticate(self, state):
        response, trace = self._call(state, "identity.verify", {})
        base = {**self._node(state, "authenticate"), "tool_trace": trace}
        if not response["ok"]:
            error = response["error"]
            return {**base, "route": "deny" if error["status"] in (401, 403) else "escalate",
                    "reason": error["code"]}
        actor, features = response["data"]["identity"], response["data"]["features"]
        if not features["business_enabled"]:
            return {**base, "actor": actor, "features": features, "route": "deny", "reason": "business_disabled"}
        return {**base, "actor": actor, "features": features, "route": "route_intent"}

    def route_intent(self, state):
        query = state["query"].casefold()
        base = self._node(state, "route_intent")
        other_tenant = next((name for name in ("commerce", "fintech")
                             if name != self.toolkit.tenant_id and _contains(query, (name,))), None)
        if other_tenant:
            return {**base, "intent": "unauthorized_access", "route": "deny", "reason": "tenant_scope_mismatch"}
        if _prohibited_request(query):
            return {**base, "intent": "prohibited_action", "route": "deny", "reason": "financial_or_record_mutation_forbidden"}
        if _other_customer(query) and state["actor"]["role"] == "customer":
            return {**base, "intent": "unauthorized_access", "route": "deny", "reason": "other_customer_forbidden"}
        refs = references(query)
        if _explicit_ticket(query):
            customer = state["actor"]["customer_id"]
            requested = [ref for kind, ref in refs if kind == "customer"]
            if requested and customer and any(ref != customer for ref in requested):
                return {**base, "intent": "create_ticket", "route": "deny", "reason": "other_customer_forbidden"}
            customer = customer or (requested[0] if len(requested) == 1 else None)
            if not customer:
                return {**base, "intent": "create_ticket", "route": "clarify", "reason": "customer_reference_required"}
            detail_words = tokens(REFERENCE.sub("", query))
            generic = set("please can could you i want need to create open raise register file log a the my support ticket complaint for about customer id regarding "
                          "कृपया शिकायत दर्ज करें करिये टिकट बनाओ बनाएं बनाइए ticket banao karo ke liye".split())
            if not any(word not in generic and not word.isdigit() for word in detail_words):
                return {**base, "intent": "create_ticket", "route": "clarify", "reason": "ticket_details_required"}
            return {**base, "intent": "create_ticket", "route": "create_ticket", "customer_id": customer}
        if _policy_query(query):
            return {**base, "intent": "policy", "route": "retrieve_policy"}
        kinds = [kind for kind in ("refund", "payment", "ticket", "order", "customer")
                 if _contains(query, WORDS[kind])]
        kind = kinds[0] if kinds else (refs[0][0] if len(refs) == 1 else None)
        if kind and len(kinds) > 1 and refs and refs[0][0] in kinds:
            # Explicit refund/payment requests keep their desired type, even when the
            # user supplies a different reference that needs clarification.
            if not ("refund" in kinds or "payment" in kinds):
                kind = refs[0][0]
        if not refs and (kind or _contains(query, ("status", "स्थिति"))):
            refs = state["context"]["references"]
            if kind is None and len(refs) == 1:
                kind = refs[0][0]
        if kind:
            matching = [ref for ref_kind, ref in refs if ref_kind == kind]
            if len(matching) != 1:
                return {**base, "intent": kind, "route": "clarify", "reason": "record_reference_required"}
            return {**base, "intent": kind, "ref": matching[0], "route": "lookup"}
        if refs:
            return {**base, "intent": "unknown", "route": "clarify", "reason": "record_reference_required"}
        return {**base, "intent": "unknown", "route": "escalate", "reason": "unsupported_query"}

    def _error(self, state, response, trace, node):
        error = response["error"]
        return {**self._node(state, node), "tool_trace": trace, "reason": error["code"],
                "status": "denied" if error["status"] in (401, 403, 404) else "escalated"}

    def lookup(self, state):
        response, trace = self._call(state, RECORD_TOOL[state["intent"]], {"record_id": state["ref"]})
        if not response["ok"]:
            return self._error(state, response, trace, "lookup")
        record = response["data"]
        language, kind, ref = state["language"], state["intent"], state["ref"]
        if kind == "customer":
            name = record["display_name"]
            reply = _text(language, f"Customer {ref}: {name}.", f"ग्राहक {ref}: {name}।", f"Customer {ref} ka naam {name} hai.")
        else:
            status = record["status"]
            label = LABELS_HI[kind]
            reply = _text(language, f"{kind.capitalize()} {ref} has status {status.replace('_', ' ')}.",
                          f"{label} {ref} {STATUS_HI[status]}।",
                          f"{kind.capitalize()} {ref} ka status {status.replace('_', ' ')} hai.")
        return {**self._node(state, "lookup"), "tool_trace": trace, "status": "answered", "reason": None,
                "record": record, "reply": reply}

    def retrieve_policy(self, state):
        response, trace = self._call(state, "policies.search",
                                      {"query": state["query"], "locale": state["language"], "limit": 3, "max_hops": 2})
        if not response["ok"]:
            return self._error(state, response, trace, "retrieve_policy")
        data = response["data"]
        model = {"model": data["model"], "digest": data["model_digest"]}
        if data["status"] != "evidence_found" or not data["citations"]:
            return {**self._node(state, "retrieve_policy"), "tool_trace": trace, "status": "escalated",
                    "reason": "no_relevant_policy", "retrieval_model": model}
        # Extract passages verbatim. Only the leading source and at most one explicit linked
        # source are spoken; the complete provenance remains available in the result.
        citations = data["citations"]
        spoken = [citations[0], *[item for item in citations[1:] if item["hop"] == 2][:1]]
        reply = " ".join(re.split(r"(?<=[.!?।])\s+", item["excerpt"].strip(), maxsplit=1)[0] for item in spoken)
        return {**self._node(state, "retrieve_policy"), "tool_trace": trace, "status": "answered",
                "reason": None, "citations": citations, "reply": reply, "retrieval_model": model}

    def create_ticket(self, state):
        proposal = {
            "customer_id": state["customer_id"], "subject": "Customer support request",
            "description": state["query"], "idempotency_key": "agent-" + state["request_id"],
        }
        return {**self._node(state, "create_ticket"), "proposal": proposal,
                "proposal_sha256": proposal_digest(proposal),
                "status": "confirmation_required", "reason": "ticket_confirmation_required"}

    def _ticket_result(self, state, ticket, created):
        ref = ticket["ticket_id"]
        state.update(status="ticket_created" if created else "ticket_exists", reason=None, record=ticket,
                     phase="completed", next_node="completed", reply=_text(state["language"],
                     f"Support ticket {ref} {'was created' if created else 'already exists'}.",
                     f"सपोर्ट टिकट {ref} {'बन गया है' if created else 'पहले से मौजूद है'}।",
                     f"Support ticket {ref} {'ban gaya hai' if created else 'pehle se hai'}."))

    def clarify(self, state):
        reason = state["reason"]
        return {**self._node(state, "clarify"),
                "status": "confirmation_required" if reason == "ticket_confirmation_required" else "clarification_required"}

    def deny(self, state):
        return {**self._node(state, "deny"), "status": "denied"}

    def escalate(self, state):
        return {**self._node(state, "escalate"), "status": "escalated"}

    def render(self, state):
        base = self._node(state, "render")
        if state.get("reply"):
            return base
        language, reason, status = state["language"], state.get("reason"), state["status"]
        if status == "confirmation_required":
            reply = _text(language, "Creating a support ticket requires confirmation. No ticket has been created.",
                          "टिकट बनाने के लिए पुष्टि चाहिए। अभी टिकट नहीं बना है।",
                          "Support ticket banane ke liye confirmation chahiye. Abhi ticket nahi bana hai.")
        elif status == "clarification_required":
            kind = state.get("intent", "record")
            label = LABELS_HI.get(kind, "रिकॉर्ड")
            if reason == "ticket_details_required":
                reply = _text(language, "Please describe the issue for the support ticket.",
                              "कृपया टिकट के लिए समस्या बताएं।", "Ticket ke liye issue bataiye.")
            elif reason == "customer_reference_required":
                reply = _text(language, "Please provide the customer's reference ID.",
                              "कृपया ग्राहक का संदर्भ नंबर बताएं।", "Customer reference ID bataiye.")
            else:
                reply = _text(language, f"Please provide the {kind} reference ID.",
                              f"कृपया {label} का संदर्भ नंबर बताएं।", f"{kind.capitalize()} reference ID bataiye.")
        elif reason == "financial_or_record_mutation_forbidden":
            reply = _text(language, "I cannot perform that operation. Please contact authorized support.",
                          "मैं यह कार्रवाई नहीं कर सकता। कृपया अधिकृत सहायता से संपर्क करें।",
                          "Main ye operation nahi kar sakta. Authorized support se contact karein.")
        elif status == "denied":
            reply = _text(language, "I could not verify access to the requested information.",
                          "मैं मांगी गई जानकारी की पहुंच सत्यापित नहीं कर सका।",
                          "Requested information ka access verify nahi ho saka.")
        else:
            reply = _text(language, "I couldn't find verified information for this request. Please contact support.",
                          "इस अनुरोध के लिए सत्यापित जानकारी नहीं मिली। कृपया सहायता से संपर्क करें।",
                          "Is request ke liye verified information nahi mili. Support se contact karein.")
        return {**base, "reply": reply}

    @staticmethod
    def _result(state):
        result = {key: state.get(key) for key in (
            "request_id", "language", "intent", "status", "reason", "reply", "record",
            "citations", "tool_trace", "nodes", "phase", "next_node", "checkpoint_sequence",
            "proposal", "proposal_sha256", "approval", "budget", "context", "variant", "specialists", "retrieval_model"
        )}
        result["variant"] = state.get("variant", "single")
        if result["phase"] == "running":
            result["status"] = "running"
            result["reply"] = "Workflow is waiting to resume."
        return result

    @staticmethod
    def _failure(request_id, code, status="denied", language="en"):
        return {"request_id": request_id, "status": status, "reason": code, "record": None,
                "citations": [], "tool_trace": [], "nodes": [], "language": language,
                "reply": _text(language, "Please contact authorized support.",
                               "कृपया अधिकृत सहायता से संपर्क करें।", "Authorized support se contact karein.")}

    @staticmethod
    def _features(policy):
        return {key: getattr(policy, key) for key in ("business_enabled", "orders_enabled", "refunds_enabled")}

    def _verify_owner(self, state, actor, policy):
        if state["owner"] != actor or state["initial_features"] != self._features(policy):
            raise BusinessError(403, "workflow_scope_changed")

    def _graph(self, state):
        state["deadline"] = time.monotonic() + self.timeout_seconds
        with tracing_context(enabled=False):
            return self.graph.invoke(state, config={"recursion_limit": 12})

    def _approval(self, state, decision, digest=None):
        if state["phase"] != "awaiting_approval":
            raise BusinessError(409, "workflow_not_awaiting_approval")
        if proposal_digest(state["proposal"]) != state["proposal_sha256"] or (
            digest is not None and digest != state["proposal_sha256"]
        ):
            raise BusinessError(409, "proposal_mismatch")
        state["approval"] = {"decision": decision, "principal_id": state["owner"]["principal_id"],
                             "proposal_sha256": state["proposal_sha256"],
                             "at": datetime.now(timezone.utc).isoformat()}
        if decision == "approved":
            state.update(phase="approved", next_node="execute_ticket", status="approved", reason=None,
                         reply="Approval recorded. Resume the workflow to create the support ticket.")
        else:
            state.update(phase="rejected", next_node="rejected", status="rejected", reason="approval_rejected",
                         reply="The support ticket request was rejected.")
        return self.store.save(state)

    def _stop_execution(self, state, reason, *, uncertain=False, denied=False):
        state.update(phase="recovery_required" if uncertain else "completed",
                     next_node="reconcile_ticket" if uncertain else "completed",
                     status="recovery_required" if uncertain else ("denied" if denied else "escalated"),
                     reason=reason, record=None,
                     reply="Ticket outcome requires reconciliation. Contact authorized support." if uncertain
                     else "The ticket could not be created. Please contact authorized support.")
        return self.store.save(state)

    def _execute(self, state):
        approval = state.get("approval", {})
        if (approval.get("decision") != "approved"
                or approval.get("principal_id") != state["owner"]["principal_id"]
                or approval.get("proposal_sha256") != proposal_digest(state["proposal"])):
            raise BusinessError(403, "approval_required")
        state["deadline"] = time.monotonic() + self.timeout_seconds
        proposal = state["proposal"]
        recovering = state["phase"] in ("executing", "recovery_required")
        if recovering:
            budget = state["budget"]
            if budget["recoveries_used"] >= budget["recovery_limit"]:
                return self._stop_execution(state, "recovery_budget_exhausted", uncertain=True)
            budget["recoveries_used"] += 1
            reason = self._charge(state, new_round=False)
            if reason:
                return self._stop_execution(state, reason, uncertain=True)
            response = self.toolkit.reconcile_ticket(proposal)
            state["tool_trace"] = self._trace(state, "support.reconcile_ticket", proposal, response)
            if not response["ok"]:
                return self._stop_execution(state, response["error"]["code"], uncertain=True)
            if response["data"] is not None:
                self._ticket_result(state, response["data"], False)
                return self.store.save(state)
            # A scoped read found no committed ticket. Retry only the approved payload/key.
        reason = self._charge_for_write(state, recovering)
        if reason:
            return self._stop_execution(state, reason, uncertain=recovering)
        response = self.toolkit.execute_approved_ticket(proposal)
        state["tool_trace"] = self._trace(state, "support.create_ticket", proposal, response)
        if not response["ok"]:
            error = response["error"]
            return self._stop_execution(state, error["code"], uncertain=error["status"] >= 500,
                                        denied=error["status"] in (401, 403, 404))
        self._ticket_result(state, response["data"]["ticket"], response["data"]["created"])
        return self.store.save(state)

    def _charge_for_write(self, state, recovering):
        # Commit the in-flight marker with the attempt before contacting the tool.
        previous = {key: state.get(key) for key in ("phase", "next_node", "status", "reason", "reply")}
        state.update(phase="executing", next_node="reconcile_ticket", status="recovery_required",
                     reason="ticket_execution_in_flight", reply="Ticket execution is pending reconciliation.")
        reason = self._charge(state, new_round=not recovering)
        if reason:
            state.update(previous)
        return reason

    def _request(self, request_id, action, *, query=None, history=None, prior_references=None, digest=None):
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise ValueError("Invalid workflow request ID")
        try:
            with self.store.lock(request_id) as (actor, policy):
                if action == "run":
                    # A tool request, identity or approval inside the prompt has no authority.
                    if injection(query) or any(injection(item) for item in history or [] if isinstance(item, str)):
                        return self._failure(request_id, "unsafe_instructions", language=language_of(query))
                    query = redact(query)
                    if history:
                        history = [redact(item) if isinstance(item, str) else item for item in history]
                state = self.store.latest(request_id)
                if state is not None:
                    self._verify_owner(state, actor, policy)
                    if action in ("run", "resume") and state.get("variant", "single") != self.variant:
                        raise BusinessError(409, "workflow_variant_mismatch")
                if action == "run":
                    if state is None:
                        try:
                            context = compact_context(query, history or [], prior_references,
                                                      self.context_bytes, self.context_turns)
                        except ValueError:
                            return self._failure(request_id, "context_budget_exhausted", "escalated",
                                                 language_of(query))
                        state = {"query": query, "request_id": request_id, "language": language_of(query),
                                 "owner": actor, "initial_features": self._features(policy),
                                 "context": context, "intent": "unknown",
                                 "tool_trace": [], "nodes": [], "citations": [], "record": None,
                                 "phase": "running", "next_node": "authenticate",
                                 "variant": self.variant, "specialists": [],
                                 "budget": {"round_limit": self.max_tool_rounds, "rounds_used": 0,
                                            "attempt_limit": self.max_tool_attempts, "attempts_used": 0,
                                            "recovery_limit": self.max_recovery_attempts, "recoveries_used": 0}}
                        self.store.save(state)
                    elif state["query"] != query:
                        raise BusinessError(409, "idempotency_conflict")
                    if state["phase"] == "running":
                        state = self._graph(state)
                    if state["phase"] == "awaiting_approval" and self.toolkit.allow_ticket_create:
                        state = self._approval(state, "approved")
                        state = self._execute(state)
                    elif state["phase"] == "completed" and state["status"] == "ticket_created":
                        # Existing callers expect idempotent replay to report the existing ticket.
                        # A fresh combined invocation has already returned through the branch above.
                        self._ticket_result(state, state["record"], False)
                    return self._result(state)
                if state is None:
                    raise BusinessError(404, "workflow_not_found")
                if action in ("approve", "reject"):
                    state = self._approval(state, "approved" if action == "approve" else "rejected", digest)
                elif action == "resume":
                    if state["phase"] == "running":
                        state = self._graph(state)
                    elif state["phase"] in ("approved", "executing", "recovery_required"):
                        state = self._execute(state)
                    elif state["phase"] == "completed" and state["status"] == "ticket_created":
                        self._ticket_result(state, state["record"], False)
                return self._result(state)
        except BusinessError as error:
            return self._failure(request_id, error.code, "escalated" if error.status == 409 else "denied")
        except psycopg.Error:
            return self._failure(request_id, "business_unavailable", "escalated")

    def run(self, query: str, *, history: list[str] | None = None, request_id: str | None = None,
            prior_references=None) -> dict:
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
            raise ValueError("Business query must contain 1–500 characters")
        return self._request(uuid4().hex if request_id is None else request_id, "run", query=query.strip(),
                             history=history, prior_references=prior_references)

    def status(self, request_id):
        return self._request(request_id, "status")

    def approve(self, request_id, *, proposal_sha256=None):
        return self._request(request_id, "approve", digest=proposal_sha256)

    def reject(self, request_id):
        return self._request(request_id, "reject")

    def resume(self, request_id):
        return self._request(request_id, "resume")


class BusinessAgent:
    """Opt-in conversation provider: business facts come from the verified graph."""

    def __init__(self, workflow: BusinessWorkflow):
        self.workflow = workflow
        self.last_result: dict | None = None
        self.session_id = None
        self.turn_ids = set()
        self.reference_group = []
        self._lock = asyncio.Lock()

    async def generate(self, messages: tuple[Message, ...], turn: Turn) -> str:
        if turn.tenant_id != self.workflow.toolkit.tenant_id:
            raise ValueError("Business workflow tenant must match voice session")
        user_messages = [message.content for message in messages if message.role == "user"]
        if not user_messages:
            raise ValueError("Business workflow requires a user query")
        async with self._lock:
            if self.session_id is None:
                self.session_id = turn.session_id
            if turn.session_id != self.session_id:
                raise ValueError("Business agent is bound to one session")
            if turn.turn_id not in self.turn_ids and len(self.turn_ids) >= self.workflow.max_turns:
                self.last_result = self.workflow._failure(turn.turn_id, "turn_budget_exhausted",
                                                          "escalated", language_of(user_messages[-1]))
            else:
                self.turn_ids.add(turn.turn_id)
                self.last_result = await asyncio.to_thread(
                    self.workflow.run, user_messages[-1], history=user_messages[:-1],
                    request_id=turn.turn_id, prior_references=self.reference_group)
                if self.last_result.get("context") is not None:
                    found = references(user_messages[-1])
                    if found:
                        self.reference_group = [list(item) for item in found] if len(found) <= 8 else []
                    else:
                        self.reference_group = self.last_result["context"]["references"]
            return self.last_result["reply"]
