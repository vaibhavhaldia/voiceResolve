"""Durable Celery outbox, retry fencing and signed missed-call callback regressions."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import time
from uuid import uuid4

import pytest

psycopg=pytest.importorskip("psycopg")
from fastapi.testclient import TestClient
from test_business_api import pg
from test_business_workflow import toolkit,credentials
from test_telephony_outbound import KEYS,headers,post
from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database,set_scope
from voiceresolve.business.service import BusinessError
from voiceresolve.config import Settings
from voiceresolve.jobs.broker import create_celery,dispatch_ready
from voiceresolve.jobs.callbacks import set_consent
from voiceresolve.jobs.store import claim,finish,due_delivery,delivery_result,enqueue_fixture,job_report,worker_scope
from voiceresolve.jobs.worker import execute,WorkerConfig
from voiceresolve.telephony.inbound import InboundRoutes
from voiceresolve.telephony.webhooks import ingest

ROUTES=InboundRoutes({"7101":"commerce","7102":"commerce","7103":"commerce","7104":"commerce",
                      "7105":"commerce","7106":"commerce","7201":"fintech"})
WAV=Path(__file__).resolve().parents[1]/"datasets/voice-en/1.0.0/audio/order-status.wav"


def db(pg):
    return Database(pg[1])


def create_fixture(pg,fail_first=2,key=None):
    with toolkit(pg,principal="agent").authenticated() as repo:
        return enqueue_fixture(repo,key or uuid4().hex,fail_first)


def report(pg,job_id,tenant="commerce",principal="admin"):
    with toolkit(pg,tenant=tenant,principal=principal).authenticated() as repo:
        return job_report(repo,job_id=job_id)


def grant(pg,dial,enabled=True,tenant="commerce"):
    with toolkit(pg,tenant=tenant,principal="admin").authenticated() as repo:
        return set_consent(repo,ROUTES,dial,enabled,1440)


def config(pg,tmp_path):
    path=tmp_path/"routes.json"
    path.write_text(json.dumps({"schema_version":1,"routes":ROUTES.routes}))
    return WorkerConfig("commerce",credentials(pg,tmp_path),path,WAV,"fake")


def due_now(pg,job_id):
    with worker_scope(db(pg),"commerce") as conn:
        conn.execute("UPDATE voice_business.jobs SET available_at=clock_timestamp() WHERE job_id=%s",(job_id,))
        conn.execute("UPDATE voice_business.job_outbox SET next_publish_at=clock_timestamp() WHERE job_id=%s",(job_id,))


def missed(dial,*,inbound=None,event_id=None,verified=True,occurred=None,reason="no_answer"):
    return json.dumps({"schema_version":1,"event_type":"missed_call","event_id":event_id or uuid4().hex,
                       "inbound_call_id":inbound or str(uuid4()),"destination":dial,"reason":reason,
                       "verified_destination":verified,"occurred_at":int(time.time()) if occurred is None else occurred},
                       separators=(",",":"),sort_keys=True).encode()


def test_persistent_fixture_retry_backoff_and_worker_fencing(pg,tmp_path):
    job,created=create_fixture(pg,key="retry-fixture")
    assert created
    repeated,created=create_fixture(pg,key="retry-fixture")
    assert not created and repeated["job_id"]==job["job_id"]
    with pytest.raises(BusinessError,match="job_idempotency_conflict"):
        create_fixture(pg,fail_first=0,key="retry-fixture")
    cfg=config(pg,tmp_path)
    result=execute(db(pg),cfg,Settings(),job["job_id"])
    assert result["attempt"]==1
    first=report(pg,job["job_id"])
    assert first["status"]=="retry_wait" and (first["available_at"]-first["updated_at"]).total_seconds()==pytest.approx(2,abs=.1)
    assert not execute(db(pg),cfg,Settings(),job["job_id"])["claimed"]
    due_now(pg,job["job_id"])
    execute(db(pg),cfg,Settings(),job["job_id"])
    second=report(pg,job["job_id"])
    assert second["status"]=="retry_wait" and (second["available_at"]-second["updated_at"]).total_seconds()==pytest.approx(4,abs=.1)
    due_now(pg,job["job_id"])
    execute(db(pg),cfg,Settings(),job["job_id"])
    final=report(pg,job["job_id"])
    assert final["status"]=="succeeded" and final["attempts"]==3
    assert [e["status"] for e in final["events"]]==["queued","running","retry_wait","running","retry_wait","running","succeeded"]
    assert not execute(db(pg),cfg,Settings(),job["job_id"])["claimed"]


def test_outbox_publish_failure_retained_and_lost_delivery_republished(pg):
    job,_=create_fixture(pg,fail_first=0)
    first=due_delivery(db(pg),"commerce")
    assert first["job_id"]==job["job_id"]
    delivery_result(db(pg),"commerce",first,False)
    assert report(pg,job["job_id"])["publish_error"]=="broker_unavailable"
    assert due_delivery(db(pg),"commerce") is None
    due_now(pg,job["job_id"])
    second=due_delivery(db(pg),"commerce")
    assert second["publish_attempts"]==2
    delivery_result(db(pg),"commerce",second,True)
    due_now(pg,job["job_id"])
    recovered=due_delivery(db(pg),"commerce")
    assert recovered["job_id"]==job["job_id"] and recovered["publish_attempts"]==3
    with worker_scope(db(pg),"commerce") as conn:
        # Eliminate this intentionally unconsumed fixture from subsequent dispatch tests.
        conn.execute("UPDATE voice_business.jobs SET status='failed' WHERE job_id=%s",(job["job_id"],))


def test_concurrent_claim_recovery_and_retry_exhaustion(pg,tmp_path):
    job,_=create_fixture(pg,fail_first=3)
    with ThreadPoolExecutor(max_workers=3) as pool:
        claims=list(pool.map(lambda _:claim(db(pg),"commerce",job["job_id"]),range(3)))
    won=[value for value in claims if value]
    assert len(won)==1
    with worker_scope(db(pg),"commerce") as conn:
        conn.execute("UPDATE voice_business.jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE job_id=%s",(job["job_id"],))
    recovered=claim(db(pg),"commerce",job["job_id"])
    assert recovered["attempts"]==2 and not finish(db(pg),"commerce",won[0],"succeeded","stale_worker")
    assert finish(db(pg),"commerce",recovered,"failed","fixture_transient_failure",retry=True)
    due_now(pg,job["job_id"])
    execute(db(pg),config(pg,tmp_path),Settings(),job["job_id"])
    result=report(pg,job["job_id"])
    assert result["status"]=="failed" and result["attempts"]==3


def test_broker_local_only_configuration_and_dispatch_failure(pg,tmp_path):
    pytest.importorskip("celery")
    app=create_celery("commerce",directory=tmp_path/"broker")
    assert app.conf.broker_url=="filesystem://" and app.conf.task_serializer=="json"
    assert app.conf.task_default_queue=="vr.jobs.commerce"
    with pytest.raises(ValueError):
        create_celery("commerce",broker_url="redis://192.0.2.1:6379/0")
    class Offline:
        def send_task(self,*args,**kwargs):
            raise OSError("unavailable")
    job,_=create_fixture(pg,fail_first=0)
    assert dispatch_ready(db(pg),"commerce",Offline())["failed"]==1
    assert report(pg,job["job_id"])["publish_error"]=="broker_unavailable"
    with worker_scope(db(pg),"commerce") as conn:
        conn.execute("UPDATE voice_business.jobs SET status='failed' WHERE job_id=%s",(job["job_id"],))


def test_missed_webhook_eligibility_and_deduplication(pg):
    with TestClient(create_app(db(pg),webhook_keys=KEYS,callback_routes=ROUTES)) as client:
        assert post(client,missed("7101")).json()["eligibility"]=="consent_required"
        grant(pg,"7101")
        unverified=post(client,missed("7101",verified=False)).json()
        assert unverified["eligibility"]=="unverified_destination" and unverified["job_id"] is None
        assert post(client,missed("7201")).json()["eligibility"]=="destination_forbidden"
        assert post(client,missed("7101",occurred=int(time.time())-1900)).json()["eligibility"]=="outside_callback_window"
        body=missed("7101")
        first=post(client,body).json()
        assert first["eligibility"]=="eligible" and first["job_status"]=="queued"
        duplicate=post(client,body).json()
        assert duplicate["duplicate"] and duplicate["job_id"]==first["job_id"]
        data=json.loads(body)
        data["event_id"]=uuid4().hex
        second=post(client,json.dumps(data).encode()).json()
        assert second["duplicate_call"] and second["job_id"]==first["job_id"]
        assert post(client,missed("7101")).json()["eligibility"]=="callback_cooldown"
        data["destination"]="7102"
        data["event_id"]=uuid4().hex
        assert post(client,json.dumps(data).encode()).status_code==409
        data=json.loads(body);data["reason"]="busy"
        assert post(client,json.dumps(data).encode()).status_code==409
        assert post(client,body+b" ",custom_headers=headers(body)).status_code==401
        with pytest.raises(BusinessError,match="job_not_found"):
            report(pg,first["job_id"],tenant="fintech")


def test_revoked_consent_skips_queued_callback_and_real_callback_is_idempotent(pg,tmp_path):
    cfg=config(pg,tmp_path)
    with TestClient(create_app(db(pg),webhook_keys=KEYS,callback_routes=ROUTES)) as client:
        grant(pg,"7102")
        revoked=post(client,missed("7102")).json()["job_id"]
        grant(pg,"7102",False)
        execute(db(pg),cfg,Settings(),revoked)
        result=report(pg,revoked)
        assert result["status"]=="skipped" and result["last_error"]=="callback_consent_revoked"
        grant(pg,"7103")
        sent=post(client,missed("7103")).json()["job_id"]
        execute(db(pg),cfg,Settings(),sent)
        result=report(pg,sent)
        assert result["status"]=="succeeded",result
        assert result["result"]["call_status"]=="completed"
        assert not execute(db(pg),cfg,Settings(),sent)["claimed"]
    with toolkit(pg,principal="admin").authenticated() as repo:
        records=repo._conn.execute("SELECT request_id,status FROM voice_business.telephony_calls WHERE request_id=ANY(%s)",
                                   (["callback-"+revoked,"callback-"+sent],)).fetchall()
        assert records==[{"request_id":"callback-"+sent,"status":"completed"}]


def test_callback_scope_consent_and_atomic_event_receipt(pg,monkeypatch):
    grant(pg,"7104")
    body=missed("7104")
    signed=headers(body)
    from voiceresolve.jobs import callbacks
    original=callbacks.enqueue
    def fail_after_enqueue(*args,**kwargs):
        original(*args,**kwargs)
        raise RuntimeError("injected before receipt commit")
    monkeypatch.setattr(callbacks,"enqueue",fail_after_enqueue)
    def receive():
        return ingest(db(pg),KEYS,"commerce","test",signed["X-Voice-Timestamp"],
                      signed["X-Voice-Signature"],body,callback_routes=ROUTES)
    with pytest.raises(RuntimeError,match="injected"):
        receive()
    with toolkit(pg,principal="admin").authenticated() as repo:
        assert not repo._conn.execute("SELECT 1 FROM voice_business.missed_calls WHERE inbound_call_id=%s",
                                       (json.loads(body)["inbound_call_id"],)).fetchone()
    monkeypatch.setattr(callbacks,"enqueue",original)
    assert receive()["job_status"]=="queued"
    with toolkit(pg,principal="customer-1").authenticated() as repo:
        with pytest.raises(BusinessError,match="jobs_forbidden"):
            set_consent(repo,ROUTES,"7104",True,10)
    with psycopg.connect(pg[1]) as conn:
        set_scope(conn,"commerce","customer","CUST-001","customer-1")
        assert conn.execute("SELECT count(*) FROM voice_business.jobs").fetchone()[0]==0


def test_callback_reconciles_committed_call_after_worker_failure(pg,tmp_path):
    from voiceresolve.jobs.worker import _callback
    cfg=config(pg,tmp_path)
    grant(pg,"7105")
    with TestClient(create_app(db(pg),webhook_keys=KEYS,callback_routes=ROUTES)) as client:
        job_id=post(client,missed("7105")).json()["job_id"]

    def lose_result(database,job,config,settings):
        completed=_callback(database,job,config,settings)
        assert completed[0]=="succeeded"
        raise RuntimeError("simulated worker interruption after call completion")

    execute(db(pg),cfg,Settings(),job_id,callback_runner=lose_result)
    assert report(pg,job_id)["status"]=="retry_wait"
    due_now(pg,job_id)
    # Reconciliation must precede reading the greeting or starting any fresh SIP call.
    execute(db(pg),replace(cfg,callback_wav=tmp_path/"now-missing.wav"),Settings(),job_id)
    final=report(pg,job_id)
    assert final["status"]=="succeeded" and final["attempts"]==2
    with toolkit(pg,principal="admin").authenticated() as repo:
        rows=repo._conn.execute("SELECT status FROM voice_business.telephony_calls WHERE request_id=%s",
                                ("callback-"+job_id,)).fetchall()
        assert rows==[{"status":"completed"}]
