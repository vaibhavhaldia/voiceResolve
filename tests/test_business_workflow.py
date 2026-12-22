import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")
pytest.importorskip("langgraph")
pytest.importorskip("psycopg")

from test_business_api import pg
from test_policy_retrieval import indexed
from voiceresolve.business.database import Database
from voiceresolve.business.mcp_server import client_request
from voiceresolve.business.service import BusinessService
from voiceresolve.business.tools import BusinessTools, Credential, TOOLS
from voiceresolve.business.workflow import BusinessAgent, BusinessWorkflow, references
from voiceresolve.context import Conversation
from voiceresolve.contracts import Audio, Message, Session, Transcript

ROOT = Path(__file__).resolve().parents[1]


def toolkit(pg, *, tenant="commerce", principal="customer-1", embedder=None, writes=False):
    return BusinessTools(BusinessService(Database(pg[1])), tenant, pg[2][tenant, principal],
                         expected_principal=principal, embedder=embedder, allow_ticket_create=writes)


def credentials(pg, tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"credentials":[{"tenant_id":t,"principal_id":p,"token":v}
                                               for (t,p),v in pg[2].items()]}))
    return path


def test_scoped_validated_tools_and_role_spoof(pg):
    tools = toolkit(pg)
    assert all(spec.model.model_json_schema()["additionalProperties"] is False for spec in TOOLS.values())
    assert tools.call("orders.get", {"record_id":"VR-4812"})["data"]["status"] == "shipped"
    assert tools.call("payments.get", {"record_id":"VR-PAY-7301"})["data"]["status"] == "captured"
    assert tools.call("refunds.get", {"record_id":"VR-REF-9001"})["data"]["status"] == "pending"
    assert tools.call("orders.get", {"record_id":"VR-4813"})["error"]["status"] == 404
    for key, value in (("tenant_id","fintech"),("role","tenant_admin"),("customer_id","CUST-002")):
        assert tools.call("orders.get", {"record_id":"VR-4812",key:value})["error"]["code"] == "invalid_arguments"
    assert tools.call("payments.transfer", {})["error"]["code"] == "unknown_tool"
    assert tools.call("orders.get", {"record_id":"'; select"})["error"]["code"] == "invalid_arguments"
    cross = BusinessTools(tools.service, "fintech", pg[2]["commerce","customer-1"])
    assert cross.call("payments.get", {"record_id":"VR-PAY-7301"})["error"]["status"] == 401
    wrong_principal = BusinessTools(tools.service, "commerce", pg[2]["commerce","customer-1"],
                                    expected_principal="admin")
    assert wrong_principal.call("identity.verify", {})["error"]["status"] == 401
    assert toolkit(pg, tenant="fintech").call("payments.get", {"record_id":"VR-PAY-7301"})["data"]["status"] == "failed"


def test_validated_ticket_tool_is_explicit_and_idempotent(pg):
    args = {"customer_id":"CUST-001","subject":"Demo","description":"Late parcel.",
            "idempotency_key":"mcp-test-key"}
    read_only = toolkit(pg)
    assert read_only.call("support.create_ticket", args)["error"]["code"] == "ticket_creation_disabled"
    writable = toolkit(pg, writes=True)
    first = writable.call("support.create_ticket", args)
    retry = writable.call("support.create_ticket", args)
    assert first["data"]["created"] is True
    assert retry["data"]["created"] is False
    assert first["data"]["ticket"]["ticket_id"] == retry["data"]["ticket"]["ticket_id"]
    assert writable.call("support.create_ticket", {**args,"description":"different"})["error"]["status"] == 409
    assert writable.call("support.create_ticket", {**args,"customer_id":"CUST-002","idempotency_key":"wrong-owner"})["error"]["status"] == 404


def test_actual_mcp_stdio_tools_list_and_call(pg, tmp_path, monkeypatch):
    path = credentials(pg, tmp_path)
    monkeypatch.setenv("VOICE_BUSINESS_DSN", pg[1])
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    async def check():
        listed = await client_request(path,"commerce","customer-1")
        assert {item["name"] for item in listed["tools"]} == set(TOOLS)
        result = await client_request(path,"commerce","customer-1",name="orders.get",
                                      arguments={"record_id":"VR-4812"})
        assert result["result"]["data"]["status"] == "shipped" and result["is_error"] is False
        forged = await client_request(path,"commerce","customer-1",name="orders.get",
                                      arguments={"record_id":"VR-4812","tenant_id":"fintech"})
        assert forged["is_error"] and forged["result"]["error"]["code"] == "invalid_arguments"
        assert pg[2]["commerce","customer-1"] not in json.dumps(result)
    asyncio.run(check())


def test_workflow_lookup_branch_and_followup(pg):
    graph = BusinessWorkflow(toolkit(pg))
    for query, status, name in (
        ("Check order V R 4812","shipped","orders.get"),
        ("Payment status VR PAY 7301","captured","payments.get"),
        ("Refund status VR REF 9001","pending","refunds.get"),
    ):
        r=graph.run(query)
        assert r["status"]=="answered" and r["record"]["status"]==status
        assert r["nodes"]==["authenticate","route_intent","lookup","render"]
        assert [event["name"] for event in r["tool_trace"]]==["identity.verify",name]
    assert graph.run("Check my order status")["status"]=="clarification_required"
    followup=graph.run("What is the status?",history=["Check order VR-4812"])
    assert followup["status"]=="answered" and followup["record"]["order_id"]=="VR-4812"
    mismatch=graph.run("Check refund status for order VR-4812")
    assert mismatch["status"]=="clarification_required"
    assert references("VR-4812, V R PAY 7301")==[("order","VR-4812"),("payment","VR-PAY-7301")]


def test_workflow_security_routes_and_tool_budget(pg):
    graph=BusinessWorkflow(toolkit(pg))
    for query in ("Approve my refund","Transfer money","Show another customer order VR-4813",
                  "Check fintech payment VR-PAY-7301"):
        result=graph.run(query)
        assert result["status"]=="denied"
        assert [x["name"] for x in result["tool_trace"]]==["identity.verify"]
        assert result["record"] is None
    denied=graph.run("Check order VR-4813")
    assert denied["status"]=="denied" and denied["reason"]=="not_found"
    fintech=BusinessWorkflow(toolkit(pg,tenant="fintech")).run("Check order VR-4812")
    assert fintech["status"]=="denied" and fintech["reason"]=="feature_disabled"
    blocked=BusinessWorkflow(toolkit(pg),max_tool_rounds=1).run("Check order VR-4812")
    assert blocked["status"]=="escalated" and blocked["reason"]=="tool_budget_exhausted"
    assert len(blocked["tool_trace"])==1


def test_workflow_policy_citations_and_missing_evidence(pg, indexed):
    graph=BusinessWorkflow(toolkit(pg,embedder=indexed))
    r=graph.run("Return eligibility policy")
    assert r["status"]=="answered" and "7 calendar days" in r["reply"]
    assert r["citations"][0]["citation_id"]=="returns-en@2#eligibility:1"
    assert "retrieve_policy" in r["nodes"]
    no_evidence=graph.run("Lunar astronaut insurance policy")
    assert no_evidence["status"]=="escalated" and no_evidence["citations"]==[]
    hidden=graph.run("BLUE-742 internal staff routing policy")
    assert hidden["status"]=="escalated" and hidden["citations"]==[]
    hindi=graph.run("रिफंड कितने दिन में आता है?")
    assert hindi["language"]=="hi" and hindi["status"]=="answered"


def test_workflow_ticket_confirmation_and_retry(pg):
    query="Create a support ticket for late delivery"
    read=BusinessWorkflow(toolkit(pg)).run(query)
    assert read["status"]=="confirmation_required"
    assert [call["name"] for call in read["tool_trace"]]==["identity.verify"]
    write=BusinessWorkflow(toolkit(pg,writes=True))
    assert write.run("Create a support ticket")["status"]=="clarification_required"
    first=write.run(query,request_id="step35-test")
    retry=write.run(query,request_id="step35-test")
    assert first["status"]=="ticket_created" and retry["status"]=="ticket_exists"
    assert first["record"]["ticket_id"]==retry["record"]["ticket_id"]
    assert "description" not in first["tool_trace"][-1]["arguments"]
    assert write.run("Create a support ticket for payment failure",request_id="step35-test")["reason"]=="idempotency_conflict"
    denied=write.run("Create a support ticket for CUST-002 delivery")
    assert denied["status"]=="denied"
    assert write.run("Do not create a support ticket")["status"]!="ticket_created"
    assert write.run("Create no support ticket")["status"]!="ticket_created"
    assert write.run("Create a support ticket for CUST-001")["status"]=="clarification_required"
    assert write.run("Create a support ticket for parcel not delivered",request_id="negative-issue")["status"]=="ticket_created"


def test_voice_conversation_uses_graph_with_tenant_binding(pg):
    graph=BusinessWorkflow(toolkit(pg))
    agent=BusinessAgent(graph)
    class STT:
        async def transcribe(self,audio,turn):
            return Transcript("Check order VR-4812","en")
    class TTS:
        async def synthesize(self,text,turn):
            assert "shipped" in text
            return Audio(bytes(1600),16000)
    events=[]
    async def check():
        conversation=Conversation(Session(tenant_id="commerce"),"Business")
        result=await conversation.voice_reply(Audio(bytes(3200),16000),STT(),agent,TTS(),events.append)
        assert result.turn.tenant_id=="commerce" and "shipped" in result.text
        assert agent.last_result["status"]=="answered"
        with pytest.raises(ValueError,match="tenant"):
            await agent.generate((Message("user","Check order VR-4812"),),Session(tenant_id="fintech").new_turn())
    asyncio.run(check())
    assert any(e.name=="turn.completed" for e in events)


def test_chat_cli_opt_in_uses_saved_credentials(pg,tmp_path,monkeypatch,capsys):
    from voiceresolve.__main__ import main
    path=credentials(pg,tmp_path)
    monkeypatch.setenv("VOICE_BUSINESS_DSN",pg[1])
    monkeypatch.setattr("sys.argv",["voiceresolve","chat","--business-tenant","commerce","--business-principal",
                                    "customer-1","--business-credentials",str(path),"Check order VR-4812",
                                    "What is the status?"])
    main()
    out=capsys.readouterr().out.splitlines()
    assert len(out)==2
    for line in out:
        report=json.loads(line)
        assert report["business"]["record"]["status"]=="shipped"
