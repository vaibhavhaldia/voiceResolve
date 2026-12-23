"""Phone and notification failure integration, authorization and shared limits."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
from fastapi.testclient import TestClient
from test_business_api import pg, auth
from test_business_workflow import toolkit
from test_jobs_callbacks import config, due_now, grant, missed, ROUTES, db, report
from test_telephony_outbound import KEYS, post, store, request
from voiceresolve.business.api import create_app
from voiceresolve.business.service import BusinessError
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio
from voiceresolve.jobs.store import claim, finish
from voiceresolve.jobs.worker import execute
from voiceresolve.telephony import operations, whatsapp
from voiceresolve.telephony.inbound import InboundRoutes
from voiceresolve.telephony.outbound import run_outbound, request_for

CALL_ROUTES=InboundRoutes({"7001":"commerce","7002":"fintech"})


def ticket(pg, tenant="commerce", principal="customer-1"):
    with toolkit(pg,tenant=tenant,principal=principal).authenticated() as repo:
        row,_=repo.create_ticket("CUST-001","Damaged parcel","Synthetic support request",uuid4().hex)
        return row["ticket_id"]


def consent(pg, enabled=True, tenant="commerce", principal="admin"):
    with toolkit(pg,tenant=tenant,principal=principal).authenticated() as repo:
        return whatsapp.consent(repo,"CUST-001","demo-customer-001",enabled,1440)


def queue(pg, tid, template="ticket_confirmation", key=None, approved=True, principal="agent"):
    with toolkit(pg,principal=principal).authenticated() as repo:
        return whatsapp.queue_notification(repo,tid,template,key or uuid4().hex,approved)


def message(pg,row):
    with toolkit(pg,principal="agent").authenticated() as repo:
        return whatsapp.status(repo,notification_id=row["notification_id"])


def policy(pg,**kwargs):
    with toolkit(pg,principal="admin").authenticated() as repo:
        return operations.set_policy(repo,**kwargs)


def test_ticket_message_consent_approval_duplicate_and_actual_worker(pg,tmp_path):
    tid=ticket(pg)
    with pytest.raises(BusinessError,match="whatsapp_consent_required"):
        queue(pg,tid)
    with pytest.raises(BusinessError,match="operation_forbidden"):
        consent(pg,principal="customer-1")
    consent(pg)
    with pytest.raises(BusinessError,match="notification_approval_required"):
        queue(pg,tid,approved=False)
    with pytest.raises(BusinessError,match="operation_forbidden"):
        queue(pg,tid,principal="customer-1")
    key="notify-confirmation-one"
    first=queue(pg,tid,key=key)
    duplicate=queue(pg,tid,key=key)
    other_request=queue(pg,tid,key="notify-confirmation-different-key")
    assert first["created"] and not duplicate["created"] and not other_request["created"]
    assert first["job_id"]==duplicate["job_id"]==other_request["job_id"]
    with pytest.raises(BusinessError,match="notification_idempotency_conflict"):
        queue(pg,tid,"ticket_followup",key=key)
    follow=queue(pg,tid,"ticket_followup")
    cfg=config(pg,tmp_path)
    for entry in (first,follow):
        assert execute(db(pg),cfg,Settings(),entry["job_id"])["committed"]
        final=message(pg,entry)
        assert final["status"]=="simulated_delivered" and final["job_status"]=="succeeded"
        assert tid in final["body"] and "Damaged parcel" not in final["body"]
        assert not execute(db(pg),cfg,Settings(),entry["job_id"])["claimed"]
    with TestClient(create_app(db(pg))) as client:
        path=f"/v1/tenants/commerce/whatsapp/notifications/{first['notification_id']}"
        assert client.get(path,headers=auth(pg,principal="agent")).status_code==200
        assert client.get(path,headers=auth(pg,principal="customer-1")).status_code==403
        assert client.get(path.replace("commerce","fintech"),headers=auth(pg,"fintech","agent")).status_code==404


def test_consent_revoked_and_stale_status_skip_before_delivery(pg,tmp_path):
    cfg=config(pg,tmp_path)
    tid=ticket(pg)
    row=queue(pg,tid)
    consent(pg,False)
    execute(db(pg),cfg,Settings(),row["job_id"])
    denied=message(pg,row)
    assert denied["status"]=="skipped" and denied["detail"]=="whatsapp_consent_revoked"
    consent(pg)
    follow=queue(pg,tid,"ticket_followup")
    with psycopg.connect(pg[0]) as conn:
        conn.execute("UPDATE voice_business.tickets SET status='closed' WHERE tenant_id='commerce' AND ticket_id=%s",(tid,))
    execute(db(pg),cfg,Settings(),follow["job_id"])
    assert message(pg,follow)["detail"]=="ticket_status_changed"
    with toolkit(pg,principal="admin").authenticated() as repo:
        for entry in (row,follow):
            assert repo._conn.execute("SELECT 1 FROM voice_business.operation_reservations WHERE operation_id=%s",
                                      (entry["notification_id"],)).fetchone() is None


def test_notification_commit_then_worker_loss_reconciles_single_delivery(pg,tmp_path):
    tid=ticket(pg)
    row=queue(pg,tid)
    job=claim(db(pg),"commerce",row["job_id"])
    with toolkit(pg,principal="agent").authenticated() as repo:
        delivered=whatsapp.dispatch(repo,job)
        assert delivered["status"]=="simulated_delivered"
    # Simulate loss of the Celery result after atomic local delivery.
    finish(db(pg),"commerce",job,"failed","injected_after_commit",retry=True)
    due_now(pg,row["job_id"])
    execute(db(pg),config(pg,tmp_path),Settings(),row["job_id"])
    assert message(pg,row)["job_status"]=="succeeded"
    with toolkit(pg,principal="agent").authenticated() as repo:
        assert repo._conn.execute("SELECT count(*) AS n FROM voice_business.operation_reservations WHERE operation_id=%s",
                                  (row["notification_id"],)).fetchone()["n"]==1


def test_exhausted_delivery_job_and_atomic_daily_call_cap(pg):
    row=queue(pg,ticket(pg))
    for i in range(3):
        if i:
            due_now(pg,row["job_id"])
        job=claim(db(pg),"commerce",row["job_id"])
        finish(db(pg),"commerce",job,"failed","injected_delivery_failure",retry=True)
    assert message(pg,row)["status"]=="failed" and message(pg,row)["job_status"]=="failed"
    current=policy(pg)["calls_today"]
    policy(pg,call_limit=current+1)
    def reserve(_):
        try:
            return store(pg).reserve(CALL_ROUTES,request(),True)[0]
        except BusinessError as error:
            return error.code
    try:
        with ThreadPoolExecutor(max_workers=3) as executor:
            results=list(executor.map(reserve,range(3)))
        admitted=[row for row in results if isinstance(row,dict)]
        assert len(admitted)==1 and results.count("operation_limit_reached")==2
        assert policy(pg)["calls_today"]==current+1
        store(pg).advance(admitted[0]["call_id"],"cancelled","test_cleanup")
    finally:
        policy(pg,call_limit=50)


def test_message_cap_and_kill_switch_block_queued_callback_and_message(pg,tmp_path):
    cfg=config(pg,tmp_path)
    limited=queue(pg,ticket(pg))
    policy(pg,message_limit=0)
    try:
        execute(db(pg),cfg,Settings(),limited["job_id"])
        assert message(pg,limited)["detail"]=="operation_limit_reached"
    finally:
        policy(pg,message_limit=50)
    grant(pg,"7101")
    with TestClient(create_app(db(pg),webhook_keys=KEYS,callback_routes=ROUTES)) as client:
        missed_event=post(client,missed("7101")).json()
        assert missed_event["eligibility"]=="eligible"
        queued=queue(pg,ticket(pg))
        stopped=client.post("/v1/tenants/commerce/telephony/operation-policy",
                            json={"enabled":False},headers=auth(pg,principal="admin"))
        assert stopped.status_code==200 and stopped.json()["enabled"] is False
        assert client.post("/v1/tenants/commerce/telephony/operation-policy",
                           json={"enabled":True},headers=auth(pg,principal="agent")).status_code==403
        try:
            with pytest.raises(BusinessError,match="operation_disabled"):
                store(pg).reserve(CALL_ROUTES,request(),True)
            execute(db(pg),cfg,Settings(),queued["job_id"])
            assert message(pg,queued)["status"]=="skipped" and message(pg,queued)["detail"]=="operation_disabled"
            execute(db(pg),cfg,Settings(),missed_event["job_id"])
            result=report(pg,missed_event["job_id"])
            assert result["status"]=="skipped" and result["last_error"]=="operation_disabled"
            blocked=post(client,missed("7101")).json()
            assert blocked["eligibility"]=="operation_disabled"
        finally:
            policy(pg,enabled=True)


def test_kill_switch_race_after_call_admission_stops_dispatch(pg,monkeypatch):
    calls=store(pg)
    admission=calls.reserve
    def reserve(*args):
        result=admission(*args)
        policy(pg,enabled=False)
        return result
    monkeypatch.setattr(calls,"reserve",reserve)
    audio=Audio(bytes(3200),16000)
    req=request_for("kill-race-call","7001","PCMU","fake",5,audio)
    try:
        result,media=asyncio.run(run_outbound(calls,CALL_ROUTES,req,True,audio,Settings(),
                               lambda *_: pytest.fail("Disabled call opened a worker")))
        assert media is None and result["call"]["status"]=="cancelled"
        assert result["call"]["events"][-1]["detail"]=="operation_disabled"
    finally:
        policy(pg,enabled=True)


def test_exact_time_limited_billable_approval_and_default_external_block(pg):
    settings=Settings()
    with toolkit(pg,principal="agent").authenticated() as repo:
        quote=operations.prepare_quote(repo,settings,"pstn","demo-7001",30,"0.01")
        with pytest.raises(BusinessError,match="billable_approval_required"):
            operations.check_billable(repo,settings,quote["quote_id"])
        with pytest.raises(BusinessError,match="operation_forbidden"):
            operations.decide_quote(repo,quote["quote_id"],quote["fingerprint"],approved=True)
    with toolkit(pg,principal="admin").authenticated() as repo:
        with pytest.raises(BusinessError,match="billable_quote_mismatch"):
            operations.decide_quote(repo,quote["quote_id"],"0"*64,approved=True)
        assert operations.decide_quote(repo,quote["quote_id"],quote["fingerprint"],approved=True)["applied"]
        assert not operations.decide_quote(repo,quote["quote_id"],quote["fingerprint"],approved=True)["applied"]
    with toolkit(pg,principal="agent").authenticated() as repo:
        with pytest.raises(BusinessError,match="external_operations_disabled"):
            operations.check_billable(repo,settings,quote["quote_id"])
    with toolkit(pg,tenant="fintech",principal="admin").authenticated() as repo:
        with pytest.raises(BusinessError,match="billable_quote_not_found"):
            operations.decide_quote(repo,quote["quote_id"],quote["fingerprint"],approved=True)
    with psycopg.connect(pg[0]) as conn:
        conn.execute("UPDATE voice_business.billable_quotes SET expires_at=clock_timestamp()-interval '1 second' WHERE quote_id=%s",(quote["quote_id"],))
    with toolkit(pg,principal="agent").authenticated() as repo:
        with pytest.raises(BusinessError,match="billable_quote_expired"):
            operations.check_billable(repo,settings,quote["quote_id"])


def test_sip_provider_failure_has_terminal_journal_and_no_repeat_dispatch(pg):
    from pathlib import Path
    from voiceresolve.audio import read_wav
    from voiceresolve.telephony.__main__ import worker_factory
    audio=read_wav(Path(__file__).resolve().parents[1]/"datasets/voice-en/1.0.0/audio/order-status.wav")
    calls=store(pg)
    req=request_for("provider-failure-loopback","7001","PCMU","fake",5,audio)
    class FailedSTT:
        async def transcribe(self,audio,turn):
            raise RuntimeError("synthetic speech provider failure")
    def workers(settings,mode):
        base=worker_factory(settings,mode,lambda _:None)
        def build(scope):
            worker=base(scope)
            worker.stt=FailedSTT()
            return worker
        return build
    async def run():
        result,media=await run_outbound(calls,CALL_ROUTES,req,True,audio,Settings(),workers)
        assert media is None and result["call"]["status"] in ("failed","timed_out")
        assert result["call"]["ended_at"] is not None
        replay,reply=await run_outbound(calls,CALL_ROUTES,req,True,audio,Settings(),
                                        lambda *_:pytest.fail("Failed call re-dispatched"))
        assert not replay["created"] and reply is None
        assert replay["call"]["call_id"]==result["call"]["call_id"]
        with toolkit(pg,principal="agent").authenticated() as repo:
            assert repo._conn.execute("SELECT count(*) AS n FROM voice_business.operation_reservations WHERE operation_id=%s",
                                      (result["call"]["call_id"],)).fetchone()["n"]==1
    asyncio.run(run())
