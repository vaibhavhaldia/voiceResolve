"""Tenant administrator dashboard boundaries and live-session metadata."""

import asyncio

import pytest

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient as AsyncClient, TestServer
from fastapi.testclient import TestClient

from test_business_api import auth, pg
from test_business_workflow import toolkit
from test_telephony_call_services import reserve_call, store, ROUTES
from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database
from voiceresolve.business.service import BusinessService
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Event, Transcript
from voiceresolve.live.rooms import LiveSettings
from voiceresolve.live.web import BrowserSessions, create_app as live_app
from voiceresolve.telephony.outbound import request_for


def test_admin_configurations_scope_and_rls(pg):
    db = Database(pg[1])
    with TestClient(create_app(db)) as client:
        base = "/v1/tenants/commerce"
        admin = auth(pg, principal="admin")
        agent = auth(pg, principal="agent")
        customer = auth(pg)
        fintech = auth(pg, tenant="fintech", principal="admin")
        features = {"business_enabled": True, "orders_enabled": False, "refunds_enabled": True}
        for endpoint in ("/admin/calls", "/admin/recordings"):
            assert client.get(base + endpoint, headers=customer).status_code == 403
            assert client.get(base + endpoint, headers=agent).status_code == 403
            assert client.get(base + endpoint, headers=fintech).status_code == 401
        assert client.put(base + "/admin/settings", headers=customer, json=features).status_code == 403
        assert client.put(base + "/admin/settings", headers=fintech, json=features).status_code == 401
        assert client.put(base + "/admin/settings", headers=admin, json={**features, "tenant_id": "fintech"}).status_code == 422
        assert client.put(base + "/admin/settings", headers=admin, json={**features, "orders_enabled": "false"}).status_code == 422
        before = client.get("/v1/tenants/fintech/settings", headers=fintech).json()
        updated = client.put(base + "/admin/settings", headers=admin, json=features)
        assert updated.status_code == 200 and updated.json()["orders_enabled"] is False
        assert client.get(base + "/orders/VR-4812", headers=customer).status_code == 403
        assert client.get("/v1/tenants/fintech/settings", headers=fintech).json() == before
        with BusinessService(db).authenticated("commerce", pg[2]["commerce", "customer-1"]) as repo:
            assert repo._conn.execute("UPDATE voice_business.tenants SET orders_enabled=true WHERE tenant_id='commerce'").rowcount == 0
        with BusinessService(db).authenticated("commerce", pg[2]["commerce", "admin"]) as repo:
            assert repo._conn.execute("UPDATE voice_business.tenants SET orders_enabled=true WHERE tenant_id='fintech'").rowcount == 0
        assert client.put(base + "/admin/settings", headers=admin, json={**features, "orders_enabled": True}).status_code == 200
        assert client.get(base + "/orders/VR-4812", headers=customer).json()["status"] == "shipped"
        policy = client.get(base + "/telephony/operation-policy", headers=admin).json()
        assert policy["paid_dispatch_enabled"] is False
        assert client.post(base + "/telephony/operation-policy", headers=agent, json={"call_limit": 3}).status_code == 403
        response = client.post(base + "/telephony/operation-policy", headers=admin, json={"call_limit": 3})
        assert response.status_code == 200 and response.json()["call_daily_limit"] == 3
        client.post(base + "/telephony/operation-policy", headers=admin, json={"call_limit": policy["call_daily_limit"]})


def test_scoped_calls_and_recordings_with_retention(pg):
    active, active_id, _ = reserve_call(pg, "admin-active")
    recorded, recording_id, _ = reserve_call(pg, "admin-recorded", retention=1)
    recorded.advance(recording_id, "answered", "answered")
    recorded.advance(recording_id, "completed", "completed")
    recorded.save_recording(recording_id, Audio(bytes(8000 * 4), 8000, 2))
    other = store(pg, tenant="fintech")
    row, _ = other.reserve(ROUTES, request_for("admin-fintech-active", "7002", "PCMU", "fake", 20, Audio(bytes(3200), 16000)), True)
    with TestClient(create_app(Database(pg[1]))) as client:
        admin = auth(pg, principal="admin")
        fintech = auth(pg, tenant="fintech", principal="admin")
        base = "/v1/tenants/commerce"
        calls = client.get(base + "/admin/calls", headers=admin).json()
        assert str(active_id) in [item["call_id"] for item in calls["active"]]
        assert str(recording_id) in [item["call_id"] for item in calls["recent"]]
        assert str(row["call_id"]) not in [item["call_id"] for item in calls["active"]]
        assert str(row["call_id"]) in [item["call_id"] for item in client.get("/v1/tenants/fintech/admin/calls", headers=fintech).json()["active"]]
        listing = client.get(base + "/admin/recordings", headers=admin).json()
        item = next(item for item in listing["items"] if item["call_id"] == str(recording_id))
        assert item["playable"] and item["duration_seconds"] == 1 and "pcm" not in item
        assert listing["playable"] >= 1
        assert client.get("/v1/tenants/fintech/admin/recordings", headers=fintech).json()["items"] == []
        path = base + f"/telephony/calls/{recording_id}/recording/audio"
        wav = client.get(path, headers=admin)
        assert wav.status_code == 200 and wav.content.startswith(b"RIFF")
        assert wav.headers["cache-control"] == "private, no-store"
        assert client.get(path.replace("commerce", "fintech"), headers=fintech).status_code == 404
        assert client.post(path.removesuffix("/audio") + "/revoke", headers=admin).status_code == 200
        assert client.get(path, headers=admin).status_code == 404
        assert next(item for item in client.get(base + "/admin/recordings", headers=admin).json()["items"]
                    if item["call_id"] == str(recording_id))["playable"] is False
    active.advance(active_id, "cancelled", "cancelled")
    other.advance(row["call_id"], "cancelled", "cancelled")


def test_live_admin_lists_only_tenant_metadata(pg, tmp_path):
    async def check():
        async def create(_live, _scope): pass
        async def delete(_live, _scope): pass
        async def worker(_live, scope, voice, ready, *, continuous, on_reply):
            ready()
            voice.emit(Event(scope.session.new_turn(), "stt.final", transcript=Transcript("PRIVATE transcript", "en")))
            await asyncio.Event().wait()
        settings = Settings(max_concurrent_sessions=2)
        live = LiveSettings("ws://127.0.0.1:7880", "test", "test-secret-" * 4)
        manager = BrowserSessions(settings, live, lambda _: None, room_creator=create, room_deleter=delete, worker_runner=worker)
        app = live_app(settings, live, tmp_path, lambda _: None, sessions=manager, mobile_service=BusinessService(Database(pg[1])))
        async with AsyncClient(TestServer(app)) as client:
            commerce = "/v1/tenants/commerce"
            fintech = "/v1/tenants/fintech"
            owner = auth(pg)
            other = auth(pg, tenant="fintech")
            admin = auth(pg, principal="admin")
            started = await (await client.post(commerce + "/voice/sessions", headers=owner, json={"mode": "conversation"})).json()
            other_started = await (await client.post(fintech + "/voice/sessions", headers=other, json={})).json()
            assert (await client.get(commerce + "/admin/voice/live", headers=owner)).status == 403
            assert (await client.get(commerce + "/admin/voice/live", headers=auth(pg, principal="agent"))).status == 403
            result = await (await client.get(commerce + "/admin/voice/live", headers=admin)).json()
            assert result["active_count"] == 1 and result["active"][0]["session_id"] == started["session_id"]
            assert result["active"][0]["principal_id"] == "customer-1" and "PRIVATE" not in str(result)
            assert "token" not in str(result) and other_started["session_id"] not in str(result)
            assert (await client.get(commerce + "/voice/sessions/" + started["session_id"], headers=admin)).status == 404
            await client.delete(commerce + "/voice/sessions/" + started["session_id"], headers=owner)
            after = await (await client.get(commerce + "/admin/voice/live", headers=admin)).json()
            assert not after["active"] and after["recent"][0]["state"] == "ended"
            await client.delete(fintech + "/voice/sessions/" + other_started["session_id"], headers=other)
    asyncio.run(check())


def test_investigation_stream_is_scoped_and_read_only(pg):
    import json

    with TestClient(create_app(Database(pg[1]))) as client:
        path = "/v1/tenants/commerce/admin/investigations"
        admin = auth(pg, principal="admin")
        query = {"query": "Check order VR-4812"}
        assert client.post(path, headers=auth(pg), json=query).status_code == 403
        assert client.post(path, headers=auth(pg, tenant="fintech", principal="admin"), json=query).status_code == 401
        assert client.post(path, headers=admin, json={**query, "tenant_id": "fintech"}).status_code == 422

        response = client.post(path, headers=admin, json=query)
        assert response.headers["content-type"].startswith("application/x-ndjson")
        assert response.headers["cache-control"] == "private, no-store"
        events = [json.loads(line) for line in response.iter_lines()]
        assert events[0] == {"kind": "started"}
        assert [event["name"] for event in events if event["kind"] == "tool_started"] == [
            "identity.verify", "orders.get", "orders.get",
        ]
        assert events[-1]["record"]["order_id"] == "VR-4812"
        assert events[-1]["record"]["status"] == "shipped"

        other = client.post(path.replace("commerce", "fintech"),
                            headers=auth(pg, tenant="fintech", principal="admin"), json=query)
        assert json.loads(list(other.iter_lines())[-1])["record"] == {}
        mutation = client.post(path, headers=admin, json={
            "query": "Create a support ticket for customer C-1001 about a missing package",
        })
        result = json.loads(list(mutation.iter_lines())[-1])
        assert result["reason"] == "investigation_read_only"
        assert "support.create_ticket" not in mutation.text


def test_byok_vault_rotation_scoping_and_request_only_quote(pg, monkeypatch):
    import base64

    from voiceresolve.business.database import connect

    key = base64.urlsafe_b64encode(bytes(range(32))).decode()
    monkeypatch.setenv("VOICE_BYOK_VAULT_KEY", key)
    admin = auth(pg, principal="admin")
    fintech = auth(pg, tenant="fintech", principal="admin")
    base = "/v1/tenants/commerce"
    config = base + "/admin/byok"
    spending = base + "/admin/spending"
    first = "test-only-provider-key"
    second = "rotated-test-provider-key"
    settings = {"provider": "openai", "credential": first, "monthly_cap_usd": "5", "session_cap_usd": "1"}

    with TestClient(create_app(Database(pg[1]))) as client:
        assert client.get(spending, headers=auth(pg, principal="agent")).status_code == 403
        assert client.put(config, headers=fintech, json=settings).status_code == 401
        assert client.put(config, headers=auth(pg), json=settings).status_code == 403
        assert client.put(config, headers=admin, json={**settings, "monthly_cap_usd": "0.50"}).status_code == 422
        assert client.get(spending, headers=admin).json()["byok"] is None

        saved = client.put(config, headers=admin, json=settings)
        assert saved.status_code == 200 and saved.json()["mode"] == "request_only"
        assert saved.json()["credential"] == "••••••••" and first not in saved.text
        assert client.post(config + "/validate", headers=admin).json() == {
            "status": "vault_verified", "provider_contacted": False,
        }
        with connect(pg[0]) as connection:
            def stored():
                return connection.execute(
                    "SELECT credential_ciphertext FROM voice_business.byok_settings WHERE tenant_id='commerce'"
                ).fetchone()["credential_ciphertext"]
            encrypted = stored()
            assert first.encode() not in encrypted
            rotated = client.put(config, headers=admin, json={**settings, "credential": second})
            assert rotated.status_code == 200 and second not in rotated.text
            assert stored() != encrypted and second.encode() not in stored()
        assert client.get(spending.replace("commerce", "fintech"), headers=fintech).json()["byok"] is None
        with BusinessService(Database(pg[1])).authenticated("commerce", pg[2]["commerce", "agent"]) as repo:
            assert not repo._conn.execute("SELECT * FROM voice_business.byok_settings").fetchall()

        quotes = base + "/telephony/billable-quotes"
        quote = client.post(quotes, headers=admin, json={"channel": "pstn", "destination": "+15550101234",
                            "max_seconds": 30, "estimate_usd": "0.05"}).json()
        decision = quotes + "/" + quote["quote_id"] + "/decision"
        assert client.post(decision, headers=admin, json={"approved": True, "fingerprint": "0" * 64}).status_code == 409
        assert client.post(decision, headers=admin, json={"approved": True, "fingerprint": quote["fingerprint"]}).status_code == 200
        blocked = client.post(decision.removesuffix("/decision") + "/check", headers=admin)
        assert blocked.status_code == 403 and blocked.json()["error"] == "external_operations_disabled"
        report = client.get(spending, headers=admin).json()
        assert report["quotes"]["approved"] == 1 and report["external_spend_usd"] == 0
        assert report["paid_dispatch_enabled"] is False
        assert first not in str(report) and second not in str(report)

        monkeypatch.delenv("VOICE_BYOK_VAULT_KEY")
        assert client.post(config + "/validate", headers=admin).status_code == 503
        assert client.delete(config, headers=admin).json() == {"byok": None}
        assert client.get(spending, headers=admin).json()["byok"] is None
