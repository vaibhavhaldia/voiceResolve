"""Opt-in bounded specialist workflow with independently retrieved evidence."""

from .workflow import BusinessWorkflow, RECORD_TOOL


class SpecialistWorkflow(BusinessWorkflow):
    """Delegate to the record or policy specialist, then require a second scoped read.

    All agents are deterministic and share one authenticated toolkit and durable
    budget. The reviewer has read-only capabilities and cannot approve a mutation.
    """

    variant = "specialist"

    def review(self, state):
        if state["intent"] == "policy":
            specialist = "policy"
            response, trace = self._call(state, "policies.search",
                                         {"query": state["query"], "locale": state["language"],
                                          "limit": 3, "max_hops": 2})
            def evidence(citations):
                return [(item["citation_id"], item["source"], item["excerpt"]) for item in citations]
            matches = (response["ok"] and response["data"]["status"] == "evidence_found"
                       and {"model": response["data"]["model"], "digest": response["data"]["model_digest"]}
                       == state["retrieval_model"]
                       and evidence(response["data"]["citations"]) == evidence(state["citations"]))
        else:
            specialist = "record"
            response, trace = self._call(state, RECORD_TOOL[state["intent"]], {"record_id": state["ref"]})
            matches = response["ok"] and response["data"] == state["record"]

        base = {**self._node(state, "specialist_review"), "tool_trace": trace,
                "specialists": [{"agent": specialist, "status": "evidence_found"},
                                {"agent": "evidence_reviewer", "status": "verified" if matches else "rejected"}]}
        if matches:
            return base
        reason = "specialist_evidence_mismatch" if response["ok"] else response["error"]["code"]
        return {**base, "status": "escalated", "reason": reason, "record": None,
                "citations": [], "reply": ""}


def workflow_for(variant):
    return {"single": BusinessWorkflow, "specialist": SpecialistWorkflow}[variant]
