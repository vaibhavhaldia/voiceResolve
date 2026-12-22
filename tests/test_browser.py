import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("livekit.rtc")
pytest.importorskip("livekit.api")
pytest.importorskip("aiohttp")
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from livekit import rtc

from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Event, Transcript, VoiceReply
from voiceresolve.live.rooms import LiveSettings
from voiceresolve.live.transport import AudioReceiver
from voiceresolve.live.vad import SpeechEndpoint
from voiceresolve.live.web import BrowserSessions, create_app


LIVE = LiveSettings("ws://127.0.0.1:7880", "test", "test-secret-" * 4)


def test_browser_sessions_create_scoped_workers_and_release_limit():
    async def check():
        created = []
        deleted = []
        seen = []

        async def create(live, scope):
            created.append(scope.name)

        async def delete(live, scope):
            deleted.append(scope.name)

        async def worker_run(live, scope, worker, ready, *, continuous, on_reply):
            assert continuous
            seen.append(scope)
            ready()
            turn = worker.conversation.session.new_turn()
            worker.emit(Event(turn, "stt.final", transcript=Transcript("hello", "en")))
            on_reply(VoiceReply(turn, Transcript("hello", "en"), "hello back", Audio(bytes(640), 16000)))
            await asyncio.Event().wait()

        manager = BrowserSessions(replace(Settings(), max_concurrent_sessions=1), LIVE,
                                  lambda _: None, room_creator=create, room_deleter=delete,
                                  worker_runner=worker_run)
        first = await manager.start()
        assert first.state == "active"
        assert first.events[-1]["text"] == "hello back"
        assert first.events[-1]["sequence"] == 2
        with pytest.raises(web.HTTPServiceUnavailable):
            await manager.start()
        await manager.stop(first)
        assert first.state == "ended"
        assert deleted == [first.scope.name]
        second = await manager.start()
        assert first.scope != second.scope
        assert first.capability != second.capability
        await manager.close()
        assert deleted == created and len(seen) == 2

    asyncio.run(check())


def test_failed_room_start_releases_browser_slot():
    async def check():
        async def create(live, scope):
            raise RuntimeError("private server detail")

        async def delete(live, scope):
            pass

        manager = BrowserSessions(Settings(), LIVE, lambda _: None, room_creator=create,
                                  room_deleter=delete)
        with pytest.raises(web.HTTPServiceUnavailable) as error:
            await manager.start()
        assert "private server detail" not in error.value.text
        assert all(session.ended_at is not None for session in manager.sessions.values())
        await manager.close()

    asyncio.run(check())


def test_browser_api_rejects_cross_origin_and_wrong_capability(tmp_path):
    async def check():
        from voiceresolve.live.web import BrowserSession
        from voiceresolve.live.rooms import RoomScope
        manager = BrowserSessions(Settings(), LIVE, lambda _: None)
        session = BrowserSession(RoomScope("tenant", "one"))
        manager.sessions["one"] = session
        app = create_app(Settings(), LIVE, tmp_path, lambda _: None, sessions=manager)

        async def handler(request):
            return web.json_response({"ok": True})

        middleware = app.middlewares[0]
        with pytest.raises(web.HTTPForbidden):
            await middleware(make_mocked_request("POST", "/api/session",
                                                 headers={"Host": "127.0.0.1:8765", "Origin": "https://evil.example"}), handler)
        with pytest.raises(web.HTTPForbidden):
            await middleware(make_mocked_request("GET", "/", headers={"Host": "evil.example"}), handler)
        correct = SimpleNamespace(match_info={"session": "one"}, headers={"Authorization": f"Bearer {session.capability}"})
        assert manager.authorize(correct) is session
        with pytest.raises(web.HTTPNotFound):
            manager.authorize(SimpleNamespace(match_info={"session": "one"}, headers={}))
        with pytest.raises(web.HTTPNotFound):
            manager.authorize(SimpleNamespace(match_info={"session": "other"}, headers=correct.headers))
        result = await middleware(make_mocked_request("GET", "/", headers={"Host": "127.0.0.1:8765"}), handler)
        assert result.headers["Cache-Control"] == "no-store"
        await manager.close()

    asyncio.run(check())


def test_continuous_receiver_can_endpoint_twice_on_same_track(monkeypatch):
    async def check():
        class Room:
            def __init__(self):
                self.handlers = {}

            def on(self, name, callback):
                self.handlers[name] = callback

            def off(self, name, callback):
                del self.handlers[name]

        # Two speech regions separated by quiet audio. Keep the stream open after the second.
        pcm = (b"\x01\x00" * 1536 + bytes(1024 * 2)) * 2 + bytes(640)
        created = []
        closed = []

        class Stream:
            async def __aiter__(self):
                for offset in range(0, len(pcm), 640):
                    chunk = pcm[offset:offset + 640]
                    yield SimpleNamespace(frame=rtc.AudioFrame(chunk, 16000, 1, len(chunk) // 2))
                    await asyncio.sleep(0)
                await asyncio.Event().wait()

            async def aclose(self):
                closed.append(True)

        def open_stream(**kwargs):
            created.append(True)
            return Stream()

        monkeypatch.setattr(rtc.AudioStream, "from_track", open_stream)
        room = Room()
        receiver = AudioReceiver(room, "user", "utterance", 10, continuous=True)
        track = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO)
        publication = SimpleNamespace(name="utterance-stream", source=rtc.TrackSource.SOURCE_MICROPHONE,
                                      sid="microphone")
        room.handlers["track_subscribed"](track, publication, SimpleNamespace(identity="user"))
        config = replace(Settings(), vad_min_speech_ms=32, vad_silence_ms=32, vad_pre_roll_ms=0)

        def detector():
            return SpeechEndpoint(config, predict=lambda window: 0.9 if any(window) else 0.01)

        async with asyncio.timeout(1):
            first = await receiver.receive(detector())
            second = await receiver.receive(detector())
        assert first.reason == second.reason == "silence"
        assert first.audio.pcm and second.audio.pcm
        assert len(created) == 1
        await receiver.close()
        assert closed == [True]

    asyncio.run(check())
