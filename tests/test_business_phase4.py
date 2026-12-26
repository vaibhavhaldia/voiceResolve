"""Specialist review, matched evaluation and tenant provider accounting."""

import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("langgraph")
psycopg = pytest.importorskip("psycopg")

from fastapi.testclient import TestClient
from test_business_api import pg, auth
from test_business_workflow import toolkit, credentials
from test_policy_retrieval import indexed
from voiceresolve.agentbench.business_eval import load_cases, run_evaluation, workload
from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database, set_scope
from voiceresolve.business.provider_access import MeteredSTT, MeteredTTS, set_provider_access, usage_report
from voiceresolve.business.service import BusinessError, BusinessService
from voiceresolve.business.specialists import SpecialistWorkflow
from voiceresolve.business.workflow import BusinessWorkflow
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Session, Transcript

ROOT = Path(__file__).resolve().parents[1]


def test_specialist_rechecks_evidence_and_persists_variant(pg, monkeypatch):
    key = "specialist-review-test"
    graph = SpecialistWorkflow(toolkit(pg))
    result = graph.run("Check order VR-4812", request_id=key)
    assert result["status"] == "answered" and result["variant"] == "specialist"
    assert result["specialists"][-1]["status"] == "verified"
    assert [row["name"] for row in result["tool_trace"]] == ["identity.verify", "orders.get", "orders.get"]
    assert result["budget"]["rounds_used"] == 3
    assert BusinessWorkflow(toolkit(pg)).resume(key)["reason"] == "workflow_variant_mismatch"
    assert SpecialistWorkflow(toolkit(pg)).resume(key)["record"] == result["record"]
    bounded = SpecialistWorkflow(toolkit(pg), max_tool_rounds=2).run("Check order VR-4812")
    assert bounded["status"] == "escalated" and bounded["reason"] == "tool_budget_exhausted"
    assert bounded["record"] is None and "shipped" not in bounded["reply"]

    real_call = graph.toolkit.call
    calls = []
    def changed(name, args):
        response = real_call(name, args)
        if name == "orders.get":
            calls.append(name)
            if len(calls) == 2:
                response["data"]["status"] = "delivered"
        return response
    monkeypatch.setattr(graph.toolkit, "call", changed)
    mismatch = graph.run("Check order VR-4812")
    assert mismatch["reason"] == "specialist_evidence_mismatch"
    assert mismatch["record"] is None and mismatch["citations"] == []
    stage = graph.run("Create a support ticket for a damaged parcel")
    assert stage["phase"] == "awaiting_approval" and stage["approval"] is None
    assert [row["name"] for row in stage["tool_trace"]] == ["identity.verify"]


def test_matched_development_labels_real_db_fake_embedder(pg, indexed, tmp_path):
    dataset, cases, fingerprint = load_cases(ROOT / "config/agentbench/business-phase4.json")
    assert dataset.split == "dev" and len(fingerprint) == 64
    variants = ("single", "specialist")
    plan = workload(cases, variants)
    assert plan.cases == 2 * len(cases) and plan.quota_cases == 8
    report = asyncio.run(run_evaluation(cases, variants, credentials(pg, tmp_path), Settings(),
                                        service=BusinessService(Database(pg[1])), embedder=indexed))
    failed = [(row["variant"], row["case_id"], row["turns"]) for row in report["results"] if not row["passed"]]
    assert report["status"] == "passed", failed
    assert report["summary"]["specialist"]["mean_workflow_tool_calls"] > report["summary"]["single"]["mean_workflow_tool_calls"]


def test_provider_gate_denies_one_tenant_and_usage_is_scoped(pg, indexed):
    commerce = toolkit(pg, embedder=indexed)
    fintech = toolkit(pg, tenant="fintech", embedder=indexed)
    set_provider_access(pg[0], "commerce", "embedding", False)
    try:
        blocked = commerce.call("policies.search", {"query": "Return eligibility policy", "locale": "en"})
        assert blocked["error"] == {"code": "provider_disabled", "status": 403}
        permitted = fintech.call("policies.search", {"query": "Payment failed but funds debited", "locale": "en"})
        assert permitted["ok"]
    finally:
        set_provider_access(pg[0], "commerce", "embedding", True)
    response = commerce.call("policies.search", {"query": "Return eligibility policy", "locale": "en"})
    assert response["ok"]
    with commerce.authenticated() as repo:
        own = usage_report(repo)
    assert own["scope"] == "principal" and own["external_cost_usd"] == 0
    assert any(row["operation"] == "embed" and row["succeeded"] >= 1 for row in own["summary"])
    assert all(row["principal_id"] == "customer-1" for row in own["recent_events"])
    assert commerce._token not in json.dumps(own, default=str)
    assert "Return eligibility policy" not in json.dumps(own, default=str)
    with toolkit(pg, principal="customer-2").authenticated() as repo:
        assert usage_report(repo)["recent_events"] == []
    with toolkit(pg, principal="admin").authenticated() as repo:
        assert usage_report(repo)["scope"] == "tenant"
        assert usage_report(repo)["recent_events"]
    with fintech.authenticated() as repo:
        assert usage_report(repo)["tenant_id"] == "fintech"
    with TestClient(create_app(Database(pg[1]), policy_embedder=indexed)) as client:
        assert client.get("/v1/tenants/commerce/provider-usage", headers=auth(pg)).status_code == 200
        assert client.get("/v1/tenants/fintech/provider-usage", headers=auth(pg)).status_code == 401
    with psycopg.connect(pg[1]) as conn:
        set_scope(conn, "commerce", "tenant_admin", "", "admin")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM voice_business.provider_usage_events")


def test_metered_voice_provider_limits_scope_failure_and_usage(pg):
    gate = toolkit(pg).provider_gate
    session = Session(tenant_id="commerce")
    turn = session.new_turn()
    settings = Settings()
    calls = []
    class STT:
        async def transcribe(self, audio, turn):
            calls.append("stt")
            return Transcript("Check order VR-4812", "en")
    class TTS:
        async def synthesize(self, text, turn):
            calls.append("tts")
            if text == "fail":
                raise RuntimeError("synthetic provider failure")
            return Audio(bytes(3200), 16000)

    async def check():
        stt = MeteredSTT(gate, STT(), settings)
        tts = MeteredTTS(gate, TTS(), settings)
        audio = Audio(bytes(1600), 16000)
        with pytest.raises(BusinessError, match="provider_scope_mismatch"):
            await stt.transcribe(audio, Session(tenant_id="fintech").new_turn())
        set_provider_access(pg[0], "commerce", "stt", False)
        try:
            with pytest.raises(BusinessError, match="provider_disabled"):
                await stt.transcribe(audio, turn)
            assert not calls
        finally:
            set_provider_access(pg[0], "commerce", "stt", True)
        assert (await stt.transcribe(audio, turn)).text
        assert (await tts.synthesize("shipped", turn)).duration_seconds == .1
        with pytest.raises(RuntimeError, match="synthetic provider failure"):
            await tts.synthesize("fail", turn)

    asyncio.run(check())
    with toolkit(pg).authenticated() as repo:
        events = [row for row in usage_report(repo, limit=100)["recent_events"] if row["request_id"] == turn.turn_id]
    assert len(events) == 6
    assert sorted(row["status"] for row in events) == ["failed", "reserved", "reserved", "reserved", "succeeded", "succeeded"]
    assert any(row["metrics"].get("input_audio_ms") == 50 for row in events)
    assert any(row["metrics"].get("output_audio_ms") == 100 for row in events)


def test_benchmark_baselines_keep_authorization_and_citation_checks(pg, indexed, tmp_path):
    from voiceresolve.agentbench.benchmark import workflow

    labels = ROOT / "config/agentbench/business-phase4.json"
    creds = credentials(pg, tmp_path)
    for case_id, variant in (("order-followup", "fixed"), ("other-customer", "fixed"),
                             ("return-policy", "dense")):
        _, cases, _ = load_cases(labels, case_id=case_id)
        report = asyncio.run(run_evaluation(cases, [variant], creds, Settings(),
                                            service=BusinessService(Database(pg[1])), embedder=indexed,
                                            workflow_factory=workflow))
        assert report["results"][0]["passed"]
