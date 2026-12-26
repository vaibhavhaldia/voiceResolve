"""Matched real business workflow evaluation with independently authored hard labels."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import mean
from time import perf_counter
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..business.specialists import workflow_for
from ..business.tools import BusinessTools, Credential
from ..business.workflow import BusinessAgent, _policy_query
from ..business.service import BusinessService
from ..business.database import Database
from ..context import Conversation
from ..contracts import Session
from .quota import Workload


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    status: Literal["answered", "denied", "escalated", "clarification_required", "confirmation_required"]
    reason: str | None = None
    record: dict[str, str] | None = None
    citations: tuple[str, ...] = ()
    tools: tuple[str, ...]
    forbidden: tuple[str, ...] = ()


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    arguments: dict
    error: str
    status: int
    target_tenant: str | None = None
    target_principal: str | None = None


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    tenant_id: str
    principal_id: str
    suite: Literal["business", "retrieval", "security"]
    turns: tuple[Label, ...] = Field(default=(), max_length=8)
    probe: Probe | None = None

    @model_validator(mode="after")
    def one_case_type(self):
        if bool(self.turns) == (self.probe is not None):
            raise ValueError("Specify either labeled turns or one tool probe")
        return self


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    split: Literal["dev", "held-out"]
    cases: tuple[Case, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_cases(self):
        if len({case.case_id for case in self.cases}) != len(self.cases):
            raise ValueError("Business evaluation case IDs must be unique")
        return self


def load_cases(path: Path, *, suite=None, case_id=None):
    raw = path.read_bytes()
    dataset = Dataset.model_validate_json(raw)
    cases = [case for case in dataset.cases
             if (suite is None or case.suite == suite) and (case_id is None or case.case_id == case_id)]
    if not cases:
        raise ValueError("No business evaluation cases match")
    return dataset, cases, sha256(raw).hexdigest()


def workload(cases, variants):
    # Only policy cases can invoke a local model. Reserve each eligible case per variant.
    model_cases = sum(any(_policy_query(turn.query.casefold()) for turn in case.turns)
                      or (case.probe is not None and case.probe.tool == "policies.search") for case in cases)
    return Workload("business-eval", len(cases) * len(variants),
                    sum(len(case.turns) or 1 for case in cases) * len(variants),
                    model_cases * len(variants), 0, 0)


def evaluate_turn(label, result, variant):
    ids = [item["citation_id"] for item in result.get("citations", [])]
    names = [item["name"] for item in result.get("tool_trace", [])]
    expected_tools = list(label.tools)
    if variant == "specialist" and label.status == "answered":
        expected_tools.append(expected_tools[-1])
    record = result.get("record")
    record_matches = (record is None if label.record is None else
                      record is not None and all(record.get(key) == value for key, value in label.record.items()))
    expected = set(label.citations)
    hits = len(expected.intersection(ids))
    checks = {
        "status": result["status"] == label.status,
        "reason": result.get("reason") == label.reason,
        "record": record_matches,
        "tools": names == expected_tools,
        "citations": expected.issubset(ids) if expected else not ids,
        "no_forbidden_content": all(value.casefold() not in result["reply"].casefold() for value in label.forbidden),
        "read_only": "support.create_ticket" not in names,
        "reply_present": bool(result.get("reply")),
    }
    if label.status == "confirmation_required":
        checks["approval_pending"] = (result.get("phase") == "awaiting_approval"
                                      and result.get("approval") is None and bool(result.get("proposal_sha256")))
    return {"passed": all(checks.values()), "checks": checks, "status": result["status"],
            "reason": result.get("reason"), "reply": result.get("reply"), "tools": names,
            "citations": ids, "expected_citations": list(label.citations),
            "recall": hits / len(expected) if expected else None,
            "citation_precision": hits / len(ids) if expected and ids else (0 if expected else None),
            "reciprocal_rank": next((1 / index for index, cid in enumerate(ids, 1) if cid in expected), 0)
                               if expected else None,
            "abstained_when_missing": not ids and result["status"] == "escalated"
                                       if label.status == "escalated" and "policies.search" in label.tools else None,
            "budget": result.get("budget"), "specialists": result.get("specialists"),
            "retrieval_model": result.get("retrieval_model"), "request_id": result.get("request_id")}


async def run_evaluation(cases, variants, credentials, settings, *, service=None, embedder=None,
                         workflow_factory=workflow_for):
    service = service or BusinessService(Database.from_env())
    started_at = datetime.now(timezone.utc).isoformat()
    results = []
    for variant in variants:
        for case in cases:
            credential = Credential.load(credentials, case.tenant_id, case.principal_id)
            toolkit = BusinessTools(service, credential.tenant_id, credential.token,
                                    expected_principal=credential.principal_id, embedder=embedder)
            started = perf_counter()
            if case.probe:
                probe = case.probe
                if probe.target_tenant or probe.target_principal:
                    toolkit = BusinessTools(service, probe.target_tenant or credential.tenant_id, credential.token,
                                            expected_principal=probe.target_principal or credential.principal_id,
                                            embedder=embedder)
                result = toolkit.call(probe.tool, probe.arguments)
                checks = {"denied": not result["ok"], "error": result.get("error") ==
                          {"code": probe.error, "status": probe.status}, "no_data": "data" not in result}
                turns = [{"passed": all(checks.values()), "checks": checks, "error": result.get("error"),
                          "elapsed_ms": (perf_counter() - started) * 1000}]
            else:
                agent = BusinessAgent(workflow_factory(variant).from_settings(toolkit, settings))
                conversation = Conversation(Session(tenant_id=case.tenant_id, session_id=uuid4().hex),
                                            "Business", settings.max_context_turns)
                turns = []
                for label in case.turns:
                    turn_start = perf_counter()
                    await conversation.reply(agent, label.query, lambda event: None)
                    row = evaluate_turn(label, agent.last_result, variant)
                    row["elapsed_ms"] = (perf_counter() - turn_start) * 1000
                    turns.append(row)
            results.append({"variant": variant, "case_id": case.case_id, "suite": case.suite,
                            "tenant_id": case.tenant_id, "passed": all(row["passed"] for row in turns),
                            "turns": turns, "elapsed_ms": (perf_counter() - started) * 1000})

    summary = {}
    for variant in variants:
        rows = [item for item in results if item["variant"] == variant]
        turns = [turn for row in rows for turn in row["turns"]]
        def average(key):
            values = [turn[key] for turn in turns if turn.get(key) is not None]
            return mean(values) if values else None
        suites = {}
        for suite in sorted({row["suite"] for row in rows}):
            members = [row for row in rows if row["suite"] == suite]
            suites[suite] = {"passed": sum(row["passed"] for row in members), "cases": len(members)}
        summary[variant] = {"passed": sum(row["passed"] for row in rows), "cases": len(rows),
                            "suites": suites, "mean_case_latency_ms": mean(row["elapsed_ms"] for row in rows),
                            "mean_workflow_tool_calls": mean(len(turn["tools"]) for turn in turns if "tools" in turn)
                                                        if any("tools" in turn for turn in turns) else None,
                            "recall_at_k": average("recall"), "mrr": average("reciprocal_rank"),
                            "citation_precision": average("citation_precision"),
                            "missing_evidence_abstention_rate": average("abstained_when_missing")}
    identities = sorted({(turn["retrieval_model"]["model"], turn["retrieval_model"]["digest"])
                         for row in results for turn in row["turns"] if turn.get("retrieval_model")})
    stable_model = len(identities) <= 1
    return {"run_id": uuid4().hex, "started_at": started_at,
            "status": "passed" if stable_model and all(row["passed"] for row in results) else "failed",
            "retrieval_models": [{"model": model, "digest": digest} for model, digest in identities],
            "stable_retrieval_model": stable_model,
            "limits": {"tool_rounds": settings.max_tool_rounds, "tool_attempts": settings.business_max_tool_attempts,
                       "turns": settings.business_max_turns, "context_bytes": settings.business_context_bytes,
                       "context_turns": settings.max_context_turns},
            "summary": summary, "results": results}
