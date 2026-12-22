import asyncio
from datetime import datetime, timezone

import pytest

pytest.importorskip("livekit.api")
pytest.importorskip("livekit.rtc")
import jwt
from livekit import api, rtc

from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Transcript
from voiceresolve.live.rooms import LiveSettings, RoomScope, create_room, join_token, room_participants
from voiceresolve.live.transport import AudioReceiver
from voiceresolve.live.worker import VoiceWorker


LIVE = LiveSettings("ws://localhost:7880", "testing", "test-secret-" * 4)


@pytest.mark.parametrize("role", ["user", "worker"])
def test_scoped_join_token(role):
    scope = RoomScope("tenant-a", "session-1")
    encoded = join_token(LIVE, scope, role, ttl=60)
    claims = jwt.decode(encoded, LIVE.api_secret, algorithms=["HS256"], issuer=LIVE.api_key)
    grant = claims["video"]
    assert claims["sub"] == role
    assert 0 < claims["exp"] - int(datetime.now(timezone.utc).timestamp()) <= 60
    assert grant["room"] == scope.name
    assert grant["roomJoin"]
    assert grant["canSubscribe"] and grant["canPublish"]
    assert grant["canPublishSources"] == ["microphone"]
    for permission in ("roomCreate", "roomAdmin", "roomList", "roomRecord",
                       "ingressAdmin", "canUpdateOwnMetadata"):
        assert grant[permission] is False
    assert grant["canPublishData"] is (role == "worker")
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(encoded, "wrong-secret-" * 4, algorithms=["HS256"])


def test_room_names_and_tenant_isolation():
    a = RoomScope("a-b", "c")
    b = RoomScope("a", "b-c")
    assert a.name != b.name
    assert a.name != RoomScope("a-b", "other").name
    assert a.session.tenant_id == "a-b"
    assert a.session.session_id == "c"
    with pytest.raises(ValueError):
        RoomScope("tenant / invalid", "session")


@pytest.mark.parametrize("role,ttl", [("admin", 60), ("worker", 0), ("user", 601)])
def test_token_rejects_privileged_role_and_invalid_expiry(role, ttl):
    with pytest.raises(ValueError):
        join_token(LIVE, RoomScope("tenant", "session"), role, ttl)


@pytest.mark.parametrize("url", [
    "wss://example.livekit.cloud:443", "ws://192.168.1.7:7880",
    "ws://127.0.0.1:7880/path", "ws://localhost:0", "ws://user@localhost:7880",
])
def test_live_url_rejects_external_or_malformed_origin(url):
    with pytest.raises(ValueError, match="local ws"):
        LiveSettings(url, "test", "secret")


def test_live_settings_require_credentials():
    assert LIVE.url == "ws://127.0.0.1:7880"
    assert LIVE.api_secret not in repr(LIVE)
    with pytest.raises(ValueError, match="LIVEKIT_API"):
        LiveSettings("ws://localhost:7880", "", "")


def test_room_api_creates_two_seat_room_and_lists_participants(monkeypatch):
    scope = RoomScope("tenant", "session")

    class RoomService:
        async def create_room(self, request):
            assert request.name == scope.name
            assert request.max_participants == 2
            return api.Room(name=request.name, max_participants=2)

        async def list_participants(self, request):
            assert request.room == scope.name
            return api.ListParticipantsResponse(participants=[
                api.ParticipantInfo(identity="worker"), api.ParticipantInfo(identity="user"),
            ])

    class Client:
        def __init__(self, url, key, secret, *, failover):
            assert url == "ws://127.0.0.1:7880" and not failover
            self.room = RoomService()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    monkeypatch.setattr(api, "LiveKitAPI", Client)
    assert asyncio.run(create_room(LIVE, scope)) == {"room": scope.name, "max_participants": 2}
    assert asyncio.run(room_participants(LIVE, scope)) == ["user", "worker"]


class FakeSTT:
    async def transcribe(self, audio, turn):
        assert audio.sample_rate == 16000 and audio.channels == 1
        return Transcript("hello", "en")


class FakeLLM:
    async def generate(self, messages, turn):
        return "hello from worker"


class FakeTTS:
    async def synthesize(self, text, turn):
        return Audio(bytes(320), 16000)


def test_worker_reuses_providers_and_scoped_turn_events():
    events = []
    scope = RoomScope("tenant", "session")
    worker = VoiceWorker(Settings(), scope, FakeSTT(), FakeLLM(), FakeTTS(), events.append)
    result = asyncio.run(worker.handle(Audio(bytes(32000), 16000)))
    assert result.turn.tenant_id == scope.tenant_id
    assert result.turn.session_id == scope.session_id
    assert result.text == "hello from worker"
    assert result.audio.pcm
    assert all(event.turn == result.turn for event in events)
    assert [e.name for e in events] == [
        "turn.started", "stt.started", "stt.completed", "llm.started",
        "llm.completed", "tts.started", "tts.completed", "turn.completed",
    ]


def test_receiver_filters_identity_and_rejects_excessive_duration(monkeypatch):
    from types import SimpleNamespace

    async def check():
        class Room:
            def on(self, event, callback):
                if event == "track_subscribed":
                    self.callback = callback

            def off(self, event, callback):
                if event == "track_subscribed":
                    assert self.callback == callback

        room = Room()
        receiver = AudioReceiver(room, "user", "utterance", 1)
        track = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO)
        publication = SimpleNamespace(name="utterance-16001", source=rtc.TrackSource.SOURCE_MICROPHONE)
        room.callback(track, publication, SimpleNamespace(identity="worker"))
        assert not receiver._ready.done()
        room.callback(track, publication, SimpleNamespace(identity="user"))
        with pytest.raises(ValueError, match="duration"):
            await receiver.receive()
        await receiver.close()

    asyncio.run(check())


@pytest.mark.parametrize("complete", [True, False])
def test_receiver_captures_declared_samples_and_tracks_end(monkeypatch, complete):
    from types import SimpleNamespace

    async def check():
        class Room:
            def __init__(self):
                self.handlers = {}

            def on(self, event, callback):
                self.handlers[event] = callback

            def off(self, event, callback):
                assert self.handlers.pop(event) == callback

        class Stream:
            closed = False

            async def __aiter__(self):
                frame = rtc.AudioFrame(bytes([1, 0]) * 320, 16000, 1, 320)
                yield SimpleNamespace(frame=frame)

            async def aclose(self):
                self.closed = True

        stream = Stream()
        monkeypatch.setattr(rtc.AudioStream, "from_track", lambda **kwargs: stream)
        room = Room()
        receiver = AudioReceiver(room, "worker", "reply", 1)
        track = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO)
        publication = SimpleNamespace(name="reply-200" if complete else "reply-400",
                                      source=rtc.TrackSource.SOURCE_MICROPHONE, sid="test")
        participant = SimpleNamespace(identity="worker")
        room.handlers["track_subscribed"](track, publication, participant)
        if complete:
            result = await receiver.receive()
            assert result.pcm == bytes([1, 0]) * 200
            assert receiver.complete
            waiter = asyncio.create_task(receiver.wait_for_end())
            await asyncio.sleep(0)
            assert not waiter.done()
            room.handlers["track_unsubscribed"](track, publication, participant)
            await waiter
        else:
            with pytest.raises(RuntimeError, match="ended"):
                await receiver.receive()
            assert not receiver.complete
        await receiver.close()
        assert stream.closed
        assert not room.handlers

    asyncio.run(check())
