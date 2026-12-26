"""Gateway pressure and shutdown tests without loading speech models."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("livekit.api")
pytest.importorskip("livekit.rtc")
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from voiceresolve.config import Settings
from voiceresolve.live.web import BrowserSessions, create_app
from voiceresolve.live.rooms import LiveSettings

LIVE = LiveSettings("ws://127.0.0.1:7880", "test", "demo-only" * 6)


def test_competing_clients_and_queue_limit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from voice_load import local, pressure
    settings = replace(Settings(), max_concurrent_sessions=5)
    report = asyncio.run(local(settings, 5))
    assert report["peak_rooms"] == report["completed"] == 5
    assert report["rejections"] == {"capacity": 1, "draining": 1}
    assert report["active_after_drain"] == 0
    for capacity in (1, 12, 500):
        assert pressure(capacity) == {"buffer_peak": capacity, "overflow_rejected": True}


def test_concurrent_admission_during_setup_and_cleanup():
    async def check():
        room = asyncio.Event()
        release = asyncio.Event()
        deleting = asyncio.Event()
        deleted = asyncio.Event()

        async def create(_live, _scope):
            room.set()
            await release.wait()

        async def delete(_live, _scope):
            deleting.set()
            await deleted.wait()

        async def worker(_live, _scope, _worker, ready, **kwargs):
            ready()
            await asyncio.Event().wait()

        gateway = BrowserSessions(replace(Settings(), max_concurrent_sessions=1, live_drain_seconds=0),
                                  LIVE, lambda _: None, room_creator=create, room_deleter=delete,
                                  worker_runner=worker)
        first = asyncio.create_task(gateway.start())
        await room.wait()
        with pytest.raises(web.HTTPServiceUnavailable) as refused:
            await gateway.start(tenant_id="other")
        assert refused.value.headers["Retry-After"] == "5"
        release.set()
        session = await first
        stop = asyncio.create_task(gateway.stop(session))
        await deleting.wait()
        with pytest.raises(web.HTTPServiceUnavailable):
            await gateway.start()
        deleted.set()
        await stop
        assert gateway.active_count == 0
        replacement = await gateway.start()
        assert replacement.scope.name != session.scope.name
        await gateway.drain()
        assert gateway.active_count == 0

    asyncio.run(check())


def test_draining_is_idempotent_and_keeps_existing_capabilities(tmp_path, monkeypatch):
    async def check():
        released = []
        finished = asyncio.Event()

        async def create(_live, _scope):
            pass

        async def delete(_live, scope):
            released.append(scope.name)

        async def worker(_live, _scope, _worker, ready, **kwargs):
            ready()
            await finished.wait()

        cfg = replace(Settings(), live_drain_seconds=2)
        gateway = BrowserSessions(cfg, LIVE, lambda _: None, room_creator=create, room_deleter=delete,
                                  worker_runner=worker)
        app = create_app(cfg, LIVE, tmp_path, lambda _: None, sessions=gateway)
        async with TestClient(TestServer(app)) as client:
            existing = await (await client.post("/api/session", json={})).json()
            deadline = gateway.begin_drain()
            assert gateway.begin_drain() is deadline
            assert (await client.get("/healthz")).status == 200
            assert (await client.get("/readyz")).status == 503
            refused = await client.post("/api/session", json={})
            assert refused.status == 503 and refused.headers["Retry-After"] == "5"
            url = "/api/session/" + existing["session_id"]
            headers = {"Authorization": "Bearer " + existing["capability"]}
            assert (await (await client.get(url, headers=headers)).json())["state"] == "active"
            finished.set()
            await deadline
            assert len(released) == 1 and gateway.active_count == 0
            assert (await (await client.get(url, headers=headers)).json())["state"] == "ended"

    monkeypatch.delenv("VOICE_OTLP_ENDPOINT", raising=False)
    asyncio.run(check())


def test_drain_expires_and_releases_each_room_once():
    async def check():
        finished = []
        deleted = []

        async def create(_live, _scope):
            pass

        async def delete(_live, scope):
            deleted.append(scope.name)

        async def worker(_live, scope, _worker, ready, **kwargs):
            ready()
            try:
                await asyncio.Event().wait()
            finally:
                finished.append(scope.name)

        gateway = BrowserSessions(replace(Settings(), live_drain_seconds=0), LIVE,
                                  lambda _: None, room_creator=create, room_deleter=delete, worker_runner=worker)
        sessions = await asyncio.gather(gateway.start(), gateway.start())
        first = gateway.begin_drain()
        await asyncio.wait_for(asyncio.gather(first, gateway.drain()), timeout=2)
        await gateway.close()
        assert sorted(finished) == sorted(deleted) == sorted(s.scope.name for s in sessions)
        assert gateway.active_count == 0 and all(s.task.done() for s in sessions)
        with pytest.raises(web.HTTPServiceUnavailable):
            await gateway.start()

    asyncio.run(check())
    with pytest.raises(ValueError):
        replace(Settings(), live_drain_seconds=-1)
