"""Real PostgreSQL lifecycle and signed webhook regressions for Steps 43–44."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import time
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from test_business_api import pg, auth
from test_business_workflow import toolkit
from voiceresolve.audio import read_wav
from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database, set_scope
from voiceresolve.business.service import BusinessError
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio
from voiceresolve.telephony.__main__ import worker_factory
from voiceresolve.telephony.inbound import InboundRoutes
from voiceresolve.telephony.outbound import CallStore, request_for, run_outbound
from voiceresolve.telephony.webhooks import WebhookKeys, generate_keys, ingest

ROUTES = InboundRoutes({"7001": "commerce", "7002": "fintech"})
WAV = Path(__file__).resolve().parents[1] / "datasets/voice-en/1.0.0/audio/order-status.wav"
KEYS = WebhookKeys([
    {"tenant_id": "commerce", "key_id": "test", "secret": "12" * 32},
    {"tenant_id": "fintech", "key_id": "test", "secret": "34" * 32},
])


def store(pg, tenant="commerce", principal="agent"):
    return CallStore(toolkit(pg, tenant=tenant, principal=principal))


def request(key=None, dial="7001", audio=None, seconds=15):
    return request_for(key or uuid4().hex, dial, "PCMU", "fake", seconds,
                       audio or Audio(bytes(3200), 16000))


def admitted(pg, tenant="commerce", key=None):
    calls = store(pg, tenant)
    row, created = calls.reserve(ROUTES, request(key, "7001" if tenant == "commerce" else "7002"), True)
    assert created
    return calls, row["call_id"]


def payload(call_id, status="answered", event_id=None):
    return json.dumps({"schema_version": 1, "event_id": event_id or uuid4().hex,
                       "call_id": str(call_id), "status": status}, separators=(",", ":")).encode()


def headers(body, tenant="commerce", timestamp=None):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    return {"X-Voice-Key-Id": "test", "X-Voice-Timestamp": timestamp,
            "X-Voice-Signature": KEYS.sign(tenant, "test", timestamp, body)}


def post(client, body, tenant="commerce", custom_headers=None):
    return client.post(f"/v1/tenants/{tenant}/telephony/webhooks/sip-local", content=body,
                       headers=custom_headers or headers(body, tenant))


def test_authorized_reservation_concurrency_conflicting_payload_and_scope(pg):
    graph = store(pg)
    req = request("step43-concurrent")
    for calls, candidate, approved, code in (
        (store(pg, principal="customer-1"), req, True, "outbound_forbidden"),
        (graph, req, False, "outbound_approval_required"),
        (graph, request(dial="7002"), True, "outbound_destination_forbidden"),
        (graph, request(dial="919999999999"), True, "outbound_destination_forbidden"),
    ):
        with pytest.raises(BusinessError, match=code):
            calls.reserve(ROUTES, candidate, approved)

    with ThreadPoolExecutor(max_workers=4) as executor:
        records = list(executor.map(lambda _: graph.reserve(ROUTES, req, True), range(4)))
    assert sum(created for _, created in records) == 1
    assert len({row["call_id"] for row, _ in records}) == 1
    call_id = records[0][0]["call_id"]
    assert graph.get(call_id=call_id)["events"][0]["detail"] == "approved_local_dispatch"
    with pytest.raises(BusinessError, match="outbound_idempotency_conflict"):
        graph.reserve(ROUTES, replace(req, codec="PCMA"), True)
    with pytest.raises(BusinessError, match="call_not_found"):
        store(pg, "fintech").get(call_id=call_id)
    with pytest.raises(BusinessError, match="outbound_forbidden"):
        store(pg, principal="customer-1").get(call_id=call_id)
    assert store(pg, principal="admin").get(call_id=call_id)["principal_id"] == "agent"


def test_real_local_outbound_call_and_repeat(pg):
    audio = read_wav(WAV)
    calls = store(pg)
    req = request("step43-transport", audio=audio)
    settings = replace(Settings(), max_call_seconds=20)
    workers = lambda settings, mode: worker_factory(settings, mode, lambda _: None)

    async def check():
        result, media = await run_outbound(calls, ROUTES, req, True, audio, settings, workers)
        assert result["created"] and result["call"]["status"] == "completed"
        assert [e["status"] for e in result["call"]["events"]] == ["dialing", "answered", "completed"]
        assert media.signaling == [100, 200, 200] and media.received_packets == 10
        cached, second = await run_outbound(calls, ROUTES, req, True, audio, settings,
                                            lambda *_: pytest.fail("Repeated request cannot build a worker"))
        assert not cached["created"] and second is None
        assert cached["call"]["call_id"] == result["call"]["call_id"]
        assert len(cached["call"]["events"]) == 3
    asyncio.run(check())


def test_cancel_running_outbound_via_scoped_operator(pg):
    audio = read_wav(WAV)
    calls = store(pg)
    req = request("step43-cancel", audio=audio)
    settings = replace(Settings(), max_call_seconds=20)

    async def check():
        task = asyncio.create_task(run_outbound(calls, ROUTES, req, True, audio, settings,
                             lambda chosen, mode: worker_factory(chosen, mode, lambda _: None)))
        try:
            async with asyncio.timeout(6):
                while True:
                    try:
                        row = await asyncio.to_thread(calls.get, request_id=req.request_id)
                    except BusinessError:
                        await asyncio.sleep(.05)
                        continue
                    if row["status"] == "answered":
                        break
                    await asyncio.sleep(.05)
            cancelled = await asyncio.to_thread(calls.cancel, call_id=row["call_id"])
            assert cancelled["status"] == "cancel_requested"
            result, _ = await task
            assert result["call"]["status"] == "cancelled"
            assert [e["status"] for e in result["call"]["events"]] == [
                "dialing", "answered", "cancel_requested", "cancelled"]
            assert not (await asyncio.to_thread(calls.cancel, call_id=row["call_id"]))["applied"]
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    asyncio.run(check())


def test_timeout_records_terminal_state(pg):
    audio = Audio(bytes(3200), 16000)
    calls = store(pg)
    req = request("step43-timeout", audio=audio, seconds=1)
    result, media = asyncio.run(run_outbound(calls, ROUTES, req, True, audio, Settings(),
                              lambda chosen, mode: worker_factory(chosen, mode, lambda _: None)))
    assert media is None and result["call"]["status"] == "timed_out"
    assert result["call"]["ended_at"] is not None


def test_webhook_authentication_malformed_timestamp_tamper_and_tenant_binding(pg):
    calls, call_id = admitted(pg)
    body = payload(call_id)
    with TestClient(create_app(Database(pg[1]), webhook_keys=KEYS)) as client:
        assert post(client, body + b" ", custom_headers=headers(body)).status_code == 401
        assert post(client, body, custom_headers=headers(body, timestamp=int(time.time()) - 301)).json()["error"] == "webhook_stale"
        assert post(client, body, custom_headers=headers(body, timestamp=int(time.time()) + 301)).status_code == 401
        assert post(client, body, tenant="fintech", custom_headers=headers(body)).status_code == 401
        assert post(client, body, tenant="fintech").status_code == 404
        malformed = b'{"schema_version":1,"schema_version":1}'
        assert post(client, malformed).status_code == 422
        oversized = b"x" * 8193
        assert post(client, oversized).status_code == 413
        assert client.post("/v1/tenants/commerce/telephony/webhooks/sip-local", content=body).status_code == 401
        assert calls.get(call_id=call_id)["status"] == "dialing"
        assert post(client, body).json()["applied"] is True
        status = client.get(f"/v1/tenants/commerce/telephony/calls/{call_id}", headers=auth(pg, principal="agent"))
        assert status.status_code == 200 and status.json()["status"] == "answered"
        assert client.get(f"/v1/tenants/fintech/telephony/calls/{call_id}", headers=auth(pg,"fintech","agent")).status_code == 404
    with TestClient(create_app(Database(pg[1]))) as client:
        assert post(client, body).status_code == 503


def test_webhook_replay_conflict_out_of_order_and_terminal_immutable(pg):
    calls, call_id = admitted(pg)
    body = payload(call_id, "answered")
    event_id = json.loads(body)["event_id"]
    with TestClient(create_app(Database(pg[1]), webhook_keys=KEYS)) as client:
        assert post(client, body).json()["applied"]
        second = post(client, body).json()
        assert second["duplicate"] and not second["applied"]
        assert post(client, payload(call_id, "ringing", event_id)).status_code == 409
        late = post(client, payload(call_id, "ringing")).json()
        assert late["disposition"] == "ignored" and late["status"] == "answered"
        assert post(client, payload(call_id, "completed")).json()["applied"]
        contradictory = post(client, payload(call_id, "failed")).json()
        assert contradictory["disposition"] == "ignored" and contradictory["status"] == "completed"
        assert client.post(f"/v1/tenants/commerce/telephony/calls/{call_id}/cancel",
                           headers=auth(pg, principal="admin")).json()["applied"] is False
    assert [e["status"] for e in calls.get(call_id=call_id)["events"]] == ["dialing","answered","completed"]


def test_concurrent_signed_events_and_transaction_rollback(pg, monkeypatch):
    calls, call_id = admitted(pg)
    body = payload(call_id, "answered")
    signed = headers(body)
    database = Database(pg[1])
    def receive(_):
        return ingest(database, KEYS, "commerce", signed["X-Voice-Key-Id"],
                      signed["X-Voice-Timestamp"], signed["X-Voice-Signature"], body)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(receive, range(4)))
    assert sum(result["applied"] for result in results) == 1
    assert sum(result["duplicate"] for result in results) == 3

    from voiceresolve.telephony import webhooks
    original = webhooks.transition
    body2 = payload(call_id, "completed")
    signed2 = headers(body2)
    def send2():
        return ingest(database, KEYS, "commerce", "test", signed2["X-Voice-Timestamp"],
                      signed2["X-Voice-Signature"], body2)
    def fail_after_transition(*args):
        original(*args)
        raise RuntimeError("injected before receipt commit")
    monkeypatch.setattr(webhooks, "transition", fail_after_transition)
    with pytest.raises(RuntimeError):
        send2()
    assert calls.get(call_id=call_id)["status"] == "answered"
    monkeypatch.setattr(webhooks, "transition", original)
    assert send2()["applied"] is True
    assert len(calls.get(call_id=call_id)["events"]) == 3


def test_webhook_key_file_access_and_rls(pg, tmp_path):
    files = tmp_path / "keys.json"
    result = generate_keys(files, ["commerce", "fintech"])
    assert result["tenants"] == ["commerce","fintech"] and files.stat().st_mode & 0o777 == 0o600
    loaded = WebhookKeys.load(files)
    assert loaded.sign("commerce", "local-v1", "123", b"{}") != loaded.sign("fintech","local-v1","123",b"{}")
    with pytest.raises(FileExistsError):
        generate_keys(files, ["commerce"])
    files.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        WebhookKeys.load(files)
    with psycopg.connect(pg[1]) as conn:
        set_scope(conn, "commerce", "customer", "CUST-001", "customer-1")
        assert conn.execute("SELECT count(*) FROM voice_business.telephony_calls").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM voice_business.telephony_webhook_events").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM voice_business.telephony_call_events")


def test_existing_call_can_be_cancelled_when_business_is_disabled(pg):
    calls, call_id = admitted(pg, key="step43-disabled-existing")
    with psycopg.connect(pg[0]) as conn:
        conn.execute("UPDATE voice_business.tenants SET business_enabled=false WHERE tenant_id='commerce'")
    try:
        with pytest.raises(BusinessError, match="outbound_forbidden"):
            calls.reserve(ROUTES, request(), True)
        assert calls.get(call_id=call_id)["status"] == "dialing"
        assert calls.cancel(call_id=call_id)["status"] == "cancel_requested"
        assert calls.advance(call_id, "cancelled", "operator_cancelled")[1]
    finally:
        with psycopg.connect(pg[0]) as conn:
            conn.execute("UPDATE voice_business.tenants SET business_enabled=true WHERE tenant_id='commerce'")


def test_cancellation_during_admission_never_dispatches(pg, monkeypatch):
    import threading
    audio = Audio(bytes(3200), 16000)
    calls = store(pg)
    req = request("step43-admission-cancel", audio=audio)
    entered = threading.Event()
    release = threading.Event()
    real_reserve = calls.reserve

    def delayed(*args):
        entered.set()
        assert release.wait(3)
        return real_reserve(*args)

    monkeypatch.setattr(calls, "reserve", delayed)

    async def check():
        task = asyncio.create_task(run_outbound(calls, ROUTES, req, True, audio, Settings(),
                                                lambda *_: pytest.fail("Cancelled admission dispatched a call")))
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        row = await asyncio.to_thread(calls.get, request_id=req.request_id)
        assert row["status"] == "cancelled"
        assert [item["status"] for item in row["events"]] == ["dialing", "cancelled"]

    asyncio.run(check())
