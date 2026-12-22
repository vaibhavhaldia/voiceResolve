"""Durable interruption, authorization and budget regression tests using PostgreSQL."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("langgraph")
psycopg = pytest.importorskip("psycopg")

from test_business_api import pg
from test_business_workflow import toolkit
from voiceresolve.business.database import set_scope
from voiceresolve.business.workflow import BusinessAgent, BusinessWorkflow, compact_context
from voiceresolve.context import Conversation
from voiceresolve.contracts import Session

QUERY = "Create a support ticket for a damaged parcel"


def tickets(pg, key):
    with psycopg.connect(pg[0]) as conn:
        return conn.execute(
            "SELECT ticket_id FROM voice_business.tickets WHERE idempotency_key=%s",
            ("agent-" + key,),
        ).fetchall()


def stage(pg, key, **limits):
    workflow = BusinessWorkflow(toolkit(pg), **limits)
    result = workflow.run(QUERY, request_id=key)
    assert result["phase"] == "awaiting_approval"
    assert result["status"] == "confirmation_required"
    assert result["proposal"]["description"] == QUERY
    assert tickets(pg, key) == []
    return workflow, result


def test_durable_approval_separate_from_execution(pg):
    key = "durable-approval"
    workflow, waiting = stage(pg, key)
    fresh = BusinessWorkflow(toolkit(pg))
    assert fresh.status(key)["proposal_sha256"] == waiting["proposal_sha256"]
    assert fresh.resume(key)["phase"] == "awaiting_approval"
    assert fresh.approve(key, proposal_sha256="wrong")["reason"] == "proposal_mismatch"
    approved = fresh.approve(key, proposal_sha256=waiting["proposal_sha256"])
    assert approved["phase"] == "approved" and tickets(pg, key) == []
    assert approved["approval"]["principal_id"] == "customer-1"
    result = workflow.resume(key)
    assert result["status"] == "ticket_created"
    assert result["checkpoint_sequence"] > approved["checkpoint_sequence"] > waiting["checkpoint_sequence"]
    assert fresh.resume(key)["record"] == result["record"]
    assert len(tickets(pg, key)) == 1
    assert fresh.run("Create a support ticket for a lost parcel", request_id=key)["reason"] == "idempotency_conflict"


def test_rejection_and_principal_isolation(pg):
    key = "rejected-approval"
    workflow, waiting = stage(pg, key)
    for other in (toolkit(pg, principal="customer-2"), toolkit(pg, tenant="fintech"), toolkit(pg, principal="admin")):
        graph = BusinessWorkflow(other)
        for operation in (graph.status, graph.approve, graph.resume, graph.reject):
            assert operation(key)["reason"] == "workflow_not_found"
    rejected = workflow.reject(key)
    assert rejected["phase"] == "rejected"
    assert workflow.resume(key)["status"] == "rejected"
    assert workflow.approve(key)["reason"] == "workflow_not_awaiting_approval"
    assert tickets(pg, key) == []
    with psycopg.connect(pg[1]) as conn:
        set_scope(conn, "commerce", "customer", "CUST-002", "customer-2")
        assert conn.execute("SELECT count(*) FROM voice_business.workflow_checkpoints WHERE request_id=%s",
                            (key,)).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM voice_business.workflow_checkpoints")


def test_crash_after_commit_reconciles_without_second_write(pg, monkeypatch):
    key = "post-commit-crash"
    workflow, _ = stage(pg, key)
    workflow.approve(key)
    real_write = workflow.toolkit.execute_approved_ticket

    def crash(arguments):
        assert real_write(arguments)["data"]["created"]
        raise RuntimeError("simulated process loss after commit")

    monkeypatch.setattr(workflow.toolkit, "execute_approved_ticket", crash)
    with pytest.raises(RuntimeError, match="process loss"):
        workflow.resume(key)
    fresh = BusinessWorkflow(toolkit(pg))
    pending = fresh.status(key)
    assert pending["phase"] == "executing"
    assert pending["budget"]["attempts_used"] == 2
    created = tickets(pg, key)
    assert len(created) == 1
    monkeypatch.setattr(fresh.toolkit, "execute_approved_ticket",
                        lambda args: pytest.fail("A reconciled ticket must not be written again"))
    recovered = fresh.resume(key)
    assert recovered["status"] == "ticket_exists"
    assert recovered["record"]["ticket_id"] == created[0][0]
    assert recovered["tool_trace"][-1]["name"] == "support.reconcile_ticket"
    assert recovered["budget"]["attempts_used"] == 3
    assert len(tickets(pg, key)) == 1


def test_crash_before_commit_retries_exact_approved_payload(pg, monkeypatch):
    key = "pre-commit-crash"
    workflow, waiting = stage(pg, key)
    workflow.approve(key)
    def crash(args):
        assert args == waiting["proposal"]
        raise RuntimeError("process loss before commit")
    monkeypatch.setattr(workflow.toolkit, "execute_approved_ticket", crash)
    with pytest.raises(RuntimeError):
        workflow.resume(key)
    assert tickets(pg, key) == []
    fresh = BusinessWorkflow(toolkit(pg))
    recovered = fresh.resume(key)
    assert recovered["status"] == "ticket_created"
    assert recovered["budget"]["rounds_used"] == 2
    assert recovered["budget"]["attempts_used"] == 4
    assert recovered["budget"]["recoveries_used"] == 1
    assert len(tickets(pg, key)) == 1


def test_recovery_attempt_limit_survives_restart(pg, monkeypatch):
    key = "recovery-budget"
    workflow, _ = stage(pg, key, max_tool_attempts=3, max_recovery_attempts=1)
    workflow.approve(key)
    monkeypatch.setattr(workflow.toolkit, "execute_approved_ticket",
                        lambda args: {"ok": False, "error": {"code": "business_unavailable", "status": 503}})
    assert workflow.resume(key)["status"] == "recovery_required"
    fresh = BusinessWorkflow(toolkit(pg), max_tool_attempts=99, max_recovery_attempts=99)
    stopped = fresh.resume(key)
    assert stopped["reason"] == "tool_attempt_budget_exhausted"
    assert stopped["budget"]["attempt_limit"] == 3
    assert stopped["budget"]["attempts_used"] == 3
    assert fresh.resume(key)["reason"] == "recovery_budget_exhausted"
    assert tickets(pg, key) == []


def test_contended_resume_writes_one_ticket(pg):
    key = "concurrent-resume"
    workflow, _ = stage(pg, key)
    workflow.approve(key)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: BusinessWorkflow(toolkit(pg)).resume(key), range(4)))
    assert any(item["status"] == "ticket_created" for item in results)
    assert {item["status"] for item in results} <= {"ticket_created", "ticket_exists", "escalated"}
    assert len(tickets(pg, key)) == 1


def test_graph_resumes_from_last_node_with_charged_attempt(pg, monkeypatch):
    key = "read-crash"
    graph = BusinessWorkflow(toolkit(pg))
    original = graph.toolkit.call

    def interrupted(name, args):
        if name == "orders.get":
            raise RuntimeError("read interruption")
        return original(name, args)

    monkeypatch.setattr(graph.toolkit, "call", interrupted)
    with pytest.raises(RuntimeError):
        graph.run("Check order VR-4812", request_id=key)
    fresh = BusinessWorkflow(toolkit(pg))
    checkpoint = fresh.status(key)
    assert checkpoint["phase"] == "running" and checkpoint["next_node"] == "lookup"
    assert checkpoint["budget"]["attempts_used"] == 2
    resumed = fresh.resume(key)
    assert resumed["status"] == "answered"
    assert resumed["record"]["status"] == "shipped"
    assert resumed["budget"]["attempts_used"] == 3
    assert resumed["nodes"] == ["authenticate", "route_intent", "lookup", "render"]


def test_context_compaction_preserves_reference_and_ambiguity(pg):
    history = ["Check order VR-4812", *["irrelevant " * 100] * 15]
    graph = BusinessWorkflow(toolkit(pg), context_bytes=180, context_turns=2)
    result = graph.run("What is the status?", history=history)
    assert result["record"]["order_id"] == "VR-4812"
    context = result["context"]
    assert context["history"] == [] and context["dropped_messages"] == 16
    assert context["bytes_used"] <= 180
    ambiguous = graph.run("What is the order status?", history=["VR-4812 VR-4813", *history[1:]])
    assert ambiguous["status"] == "clarification_required"
    assert graph.run("a" * 400)["reason"] == "context_budget_exhausted"
    hindi = compact_context("स्थिति?", ["ऑर्डर VR-4812"] * 4, None, 180, 2)
    payload = {"query": "स्थिति?", "history": hindi["history"], "references": hindi["references"]}
    assert hindi["bytes_used"] == len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())


def test_session_keeps_reference_after_conversation_window_and_stops_at_turn_limit(pg):
    async def check():
        agent = BusinessAgent(BusinessWorkflow(toolkit(pg), max_turns=4, context_turns=1))
        conversation = Conversation(Session(tenant_id="commerce"), "Business", 1)
        for query in ("Check order VR-4812", "What is the status?", "What is the status?", "What is the status?"):
            assert "shipped" in await conversation.reply(agent, query, lambda event: None)
        await conversation.reply(agent, "What is the status?", lambda event: None)
        assert agent.last_result["reason"] == "turn_budget_exhausted"
        assert agent.last_result["tool_trace"] == []
        assert len(agent.turn_ids) == 4
    asyncio.run(check())


def test_dispatch_deadline_prevents_next_tool(pg, monkeypatch):
    from voiceresolve.business import workflow as workflow_module

    graph = BusinessWorkflow(toolkit(pg), timeout_seconds=1)
    original = graph.toolkit.call
    now = [100.0]
    # Patch this module's clock without altering other runtime clocks.
    class Clock:
        @staticmethod
        def monotonic():
            return now[0]
    monkeypatch.setattr(workflow_module, "time", Clock)

    def call(name, args):
        assert name == "identity.verify"
        response = original(name, args)
        now[0] += 2
        return response

    monkeypatch.setattr(graph.toolkit, "call", call)
    result = graph.run("Check order VR-4812")
    assert result["reason"] == "execution_deadline_exceeded"
    assert result["budget"]["attempts_used"] == 1
