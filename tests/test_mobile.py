"""Native gateway regressions against the same tenant authentication database."""

import asyncio
from datetime import datetime, timezone

import pytest

pytest.importorskip("livekit.rtc")
pytest.importorskip("livekit.api")
pytest.importorskip("aiohttp")
import jwt
from aiohttp.test_utils import TestClient, TestServer

from test_business_api import auth, pg
from voiceresolve.business.database import Database
from voiceresolve.business.service import BusinessService
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Event, Message, Transcript, VoiceReply
from voiceresolve.live.rooms import LiveSettings
from voiceresolve.live.web import BrowserSessions, create_app


LIVE = LiveSettings("ws://127.0.0.1:7880", "test", "test-secret-" * 4)


def test_mobile_authentication_join_scope_and_session_ownership(pg, tmp_path):
    async def check():
        created, deleted, logged = [], [], []

        async def create(_live, scope):
            created.append(scope)

        async def delete(_live, scope):
            deleted.append(scope)

        async def run(_live, scope, worker, ready, *, continuous, on_reply):
            assert continuous and worker.conversation.session.tenant_id == scope.tenant_id
            ready()
            worker.emit(Event(scope.session.new_turn(), "stt.final", transcript=Transcript("private", "en")))
            await asyncio.Event().wait()

        manager = BrowserSessions(Settings(), LIVE, logged.append, room_creator=create,
                                  room_deleter=delete, worker_runner=run)
        app = create_app(Settings(), LIVE, tmp_path, logged.append, sessions=manager,
                         mobile_service=BusinessService(Database(pg[1])))
        async with TestClient(TestServer(app)) as client:
            root = "/v1/tenants/commerce"
            start = root + "/voice/sessions"
            owner = auth(pg)
            other = auth(pg, principal="customer-2")
            fintech = auth(pg, tenant="fintech")
            assert (await client.get(root + "/me")).status == 401
            assert (await client.get(root + "/me", headers=fintech)).status == 401
            assert (await client.post(start, headers=fintech, json={})).status == 401
            assert created == []
            response = await client.get(root + "/me", headers=owner)
            assert await response.json() == {"tenant_id": "commerce", "principal_id": "customer-1",
                                              "role": "customer", "customer_id": "CUST-001"}
            assert response.headers["Cache-Control"] == "no-store"
            forbidden = {**owner, "Origin": "https://evil.example"}
            assert (await client.post(start, headers=forbidden, json={})).status == 403
            response = await client.post(start, headers=owner,
                                         json={"tenant_id": "fintech", "principal_id": "customer-2", "role": "admin"})
            assert response.status == 201
            result = await response.json()
            session_id = result["session_id"]
            session = manager.sessions[session_id]
            assert result.keys() == {"session_id", "room", "url", "token", "mode"}
            assert result["mode"] == "conversation"
            assert session.scope.tenant_id == "commerce" and session.principal_id == "customer-1"
            assert session.scope.name == result["room"] and result["url"] == LIVE.url
            claims = jwt.decode(result["token"], LIVE.api_secret, algorithms=["HS256"], issuer=LIVE.api_key)
            assert claims["sub"] == "user" and claims["video"]["room"] == result["room"]
            assert claims["video"]["canPublishSources"] == ["microphone"]
            assert claims["video"]["canPublishData"] is False
            assert claims["video"]["roomAdmin"] is False
            assert 0 < claims["exp"] - int(datetime.now(timezone.utc).timestamp()) <= 120
            assert logged[-1].transcript is None
            route = start + "/" + session_id
            assert (await client.get(route, headers=other)).status == 404
            assert (await client.delete(route, headers=other)).status == 404
            assert (await client.get(route, headers=fintech)).status == 401
            assert (await client.delete(route.replace("commerce", "fintech"), headers=fintech)).status == 404
            browser_capability = {"Authorization": f"Bearer {session.capability}"}
            assert (await client.get(f"/api/session/{session_id}", headers=browser_capability)).status == 404
            assert (await client.get(route, headers=browser_capability)).status == 401
            assert (await client.get(route, headers=owner)).status == 200
            assert (await client.get(route, headers={**owner, "Host": "evil.example"})).status == 403
            response = await client.delete(route, headers=owner)
            archived = await response.json()
            assert archived["state"] == "ended" and archived["history_saved"]
            assert archived["turns"][0]["text"] == "private"
            assert archived["summary"]["outcome"] == "needs_follow_up"
            assert (await client.delete(route, headers=owner)).status == 200
            assert deleted == created
            manager.sessions.clear()  # History is durable independently of the live session cache.
            assert (await client.get(route, headers=owner)).status == 200
            assert (await client.get(route, headers=other)).status == 404
            assert (await client.get(route.replace("commerce", "fintech"), headers=fintech)).status == 404
            listing = await (await client.get(start, headers=owner)).json()
            assert session_id in {item["session_id"] for item in listing["items"]}
            assert (await (await client.get(start, headers=other)).json())["items"] == []
            assert (await client.delete(route, headers=owner)).status == 200
            assert (await client.get(start + "?limit=51", headers=owner)).status == 400

    asyncio.run(check())


def test_mobile_api_disabled_by_default(tmp_path):
    async def check():
        app = create_app(Settings(), LIVE, tmp_path, lambda _: None)
        async with TestClient(TestServer(app)) as client:
            assert (await client.get("/v1/tenants/commerce/me")).status == 404
    asyncio.run(check())



def test_business_call_transcript_verified_resolution_and_interruption(pg, tmp_path):
    async def check():
        async def create(_live, scope):
            pass

        async def delete(_live, scope):
            pass

        async def run(_live, scope, worker, ready, *, continuous, on_reply):
            ready()
            first = scope.session.new_turn()
            second = scope.session.new_turn()
            worker.emit(Event(first, "vad.speech_started"))
            worker.emit(Event(first, "stt.partial", transcript=Transcript("tentative", "en")))
            worker.emit(Event(first, "turn.interrupted", related_turn_id=second.turn_id))
            # Late partial and reply must not resurrect the interrupted response.
            worker.emit(Event(first, "stt.final", transcript=Transcript("stale", "en")))
            on_reply(VoiceReply(first, Transcript("stale", "en"), "stale reply", Audio(b"\0\0", 16000)))
            worker.emit(Event(second, "vad.speech_started"))
            transcript = Transcript("Check order VR-4812", "en")
            worker.emit(Event(second, "stt.final", transcript=transcript))
            reply = await worker.llm.generate((Message("user", transcript.text),), second)
            assert "shipped" in reply.lower()
            on_reply(VoiceReply(second, transcript, reply, Audio(b"\0\0", 16000)))
            await asyncio.Event().wait()

        logs = []
        database = Database(pg[1])
        manager = BrowserSessions(Settings(), LIVE, logs.append, room_creator=create,
                                  room_deleter=delete, worker_runner=run)
        app = create_app(Settings(), LIVE, tmp_path, logs.append, sessions=manager,
                         mobile_service=BusinessService(database))
        async with TestClient(TestServer(app)) as client:
            root = "/v1/tenants/commerce/voice/sessions"
            owner = auth(pg)
            assert (await client.post(root, headers=owner, json={"mode": "invalid"})).status == 400
            response = await client.post(root, headers=owner, json={"mode": "business"})
            assert response.status == 201
            route = root + "/" + (await response.json())["session_id"]
            for _ in range(100):
                live = await (await client.get(route, headers=owner)).json()
                if live["turns"] and live["turns"][-1]["status"] == "completed":
                    break
                await asyncio.sleep(.02)
            assert live["mode"] == "business"
            assert live["turns"][0]["status"] == "interrupted" and not live["turns"][0]["reply"]
            assert live["turns"][1]["business"] == {"status": "answered", "intent": "order",
                                                     "reference": "VR-4812", "record_status": "shipped"}
            assert live["summary"]["outcome"] == "verified_answer"
            final = await (await client.delete(route, headers=owner)).json()
            assert final["history_saved"] is True and final["turns"][0]["text"] == ""
            assert final["summary"]["completed_turns"] == final["summary"]["interrupted_turns"] == 1
            assert all(event.transcript is None for event in logs)
            manager.sessions.clear()
            archived = await (await client.get(route, headers=owner)).json()
            assert archived["summary"] == final["summary"] and archived["turns"] == final["turns"]
            assert (await client.get(route, headers=auth(pg, principal="customer-2"))).status == 404
            assert (await client.get(route, headers=auth(pg, principal="admin"))).status == 404
            # Verify the database boundary itself, even if a future API forgets filters.
            with BusinessService(database).authenticated("commerce", pg[2]["commerce", "customer-2"]) as repo:
                assert repo._conn.execute("SELECT count(*) AS total FROM voice_business.mobile_voice_history").fetchone()["total"] == 0

    asyncio.run(check())
