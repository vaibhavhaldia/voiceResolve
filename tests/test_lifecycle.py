import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from voiceresolve.config import Settings
from voiceresolve.context import Conversation
from voiceresolve.contracts import Audio, Session, Transcript
from voiceresolve.live.lifecycle import ResponseOutput, session_slot
from voiceresolve.live.rooms import RoomScope
from voiceresolve.live.worker import VoiceWorker


AUDIO = Audio(bytes(640), 16000)


class STT:
    async def transcribe(self, audio, turn):
        return Transcript("my question", "en")


class LLM:
    async def stream_generate(self, messages, turn):
        yield "First sentence. "
        yield "Second sentence."


class TTS:
    def __init__(self):
        self.spoken = []

    async def synthesize(self, text, turn):
        self.spoken.append(text)
        return AUDIO


def test_cancellation_during_playout_does_not_commit_unheard_reply():
    async def check():
        conversation = Conversation(Session(), "system")
        events = []
        finishing = asyncio.Event()

        async def send(audio):
            pass

        async def drain():
            finishing.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(conversation.voice_reply(
            AUDIO, STT(), LLM(), TTS(), events.append, on_audio=send, on_audio_done=drain,
        ))
        await finishing.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(conversation.messages) == 1
        assert events[-1].name == "turn.cancelled"
        assert not any(event.name == "turn.completed" for event in events)

        async def finish():
            pass

        reply = await conversation.voice_reply(
            AUDIO, STT(), LLM(), TTS(), events.append, on_audio=send, on_audio_done=finish,
        )
        assert conversation.messages[-1].content == reply.text
        assert len(conversation.messages) == 3

    asyncio.run(check())


def test_filler_is_truthful_and_precedes_main_audio():
    async def check():
        tts = TTS()
        events = []
        worker = VoiceWorker(replace(Settings(), live_filler_delay_ms=1), RoomScope("tenant", "one"),
                             STT(), LLM(), tts, events.append)
        played = []

        async def send(audio):
            played.append(audio)

        turn = worker.conversation.session.new_turn()
        output = ResponseOutput(worker, turn, send)
        await output.maybe_fill(lambda: "en")
        await output.send_main(AUDIO)
        assert tts.spoken == ["One moment, please."]
        assert len(played) == 2
        assert [e.name for e in events] == ["filler.started", "filler.completed"]
        assert len(worker.conversation.messages) == 1

    asyncio.run(check())


@pytest.mark.parametrize("delay,language", [(0, "en"), (1, "hi")])
def test_filler_can_be_disabled_or_uses_hindi(delay, language):
    async def check():
        tts = TTS()
        worker = VoiceWorker(replace(Settings(), live_filler_delay_ms=delay),
                             RoomScope("tenant", "one"), STT(), LLM(), tts, lambda _: None)

        async def send(audio):
            pass

        output = ResponseOutput(worker, worker.conversation.session.new_turn(), send)
        await output.maybe_fill(lambda: language)
        assert tts.spoken == (["एक क्षण, कृपया।"] if delay else [])

    asyncio.run(check())


def test_filler_suppressed_if_main_response_is_ready():
    async def check():
        tts = TTS()
        worker = VoiceWorker(replace(Settings(), live_filler_delay_ms=5),
                             RoomScope("tenant", "one"), STT(), LLM(), tts, lambda _: None)

        async def send(audio):
            pass

        output = ResponseOutput(worker, worker.conversation.session.new_turn(), send)
        await output.send_main(AUDIO)
        await output.maybe_fill(lambda: None)
        assert not tts.spoken

    asyncio.run(check())


def test_slow_filler_does_not_play_after_main_chunk():
    async def check():
        started = asyncio.Event()
        release = asyncio.Event()
        events = []
        played = []

        class SlowTTS:
            async def synthesize(self, text, turn):
                started.set()
                await release.wait()
                return AUDIO

        worker = VoiceWorker(replace(Settings(), live_filler_delay_ms=1),
                             RoomScope("tenant", "one"), STT(), LLM(), SlowTTS(), events.append)

        async def send(audio):
            played.append(audio)

        output = ResponseOutput(worker, worker.conversation.session.new_turn(), send)
        task = asyncio.create_task(output.maybe_fill(lambda: "en"))
        await started.wait()
        await output.send_main(AUDIO)
        release.set()
        await task
        assert played == [AUDIO]
        assert events[-1].name == "filler.skipped"

    asyncio.run(check())


def test_local_session_admission_limit_releases_slot(tmp_path):
    with session_slot(2, tmp_path):
        with session_slot(2, tmp_path):
            with pytest.raises(RuntimeError, match="Maximum concurrent"):
                with session_slot(2, tmp_path):
                    pytest.fail("third session should not be admitted")
        with session_slot(2, tmp_path):
            pass
    with session_slot(2, tmp_path):
        pass


@pytest.mark.parametrize("key,value", [
    ("VOICE_LIVE_IDLE_TIMEOUT_SECONDS", "0"),
    ("VOICE_LIVE_SPEECH_TIMEOUT_SECONDS", "-1"),
    ("VOICE_LIVE_RESPONSE_TIMEOUT_SECONDS", "0"),
    ("VOICE_LIVE_MAX_UTTERANCES", "0"),
    ("VOICE_LIVE_FILLER_DELAY_MS", "-1"),
])
def test_invalid_lifecycle_limits(key, value):
    with pytest.raises(ValueError):
        Settings.from_env({key: value})


def test_stale_publisher_cannot_submit_frames_and_clears_native_queue():
    pytest.importorskip("livekit.rtc")
    from voiceresolve.live.transport import StreamingPublisher, REPLY_INTERRUPTED_TOPIC

    async def check():
        events = []
        packets = []
        submitted = []
        cleared = []
        unpublished = []
        turn = Session().new_turn()
        next_turn = Session(turn.tenant_id, turn.session_id).new_turn()

        class Source:
            queued_duration = 0.01

            async def capture_frame(self, frame):
                submitted.append(bytes(frame.data))

            def clear_queue(self):
                cleared.append(True)

            async def aclose(self):
                pass

        class Participant:
            async def publish_data(self, payload, **kwargs):
                packets.append((payload, kwargs))

            async def unpublish_track(self, sid):
                unpublished.append(sid)

        room = SimpleNamespace(local_participant=Participant(), isconnected=lambda: True)
        sink = StreamingPublisher(room, turn, events.append, 0)
        sink.source = Source()
        sink.publication = SimpleNamespace(sid="old")
        await sink.send(AUDIO)
        sink.invalidate(interrupted=True, related_turn=next_turn)
        with pytest.raises(asyncio.CancelledError):
            await sink.send(AUDIO)
        with pytest.raises(asyncio.CancelledError):
            await sink.finish()
        await sink.close()
        assert len(submitted) == 1
        assert len(cleared) == 2
        assert unpublished == ["old"]
        assert packets[0][1]["topic"] == REPLY_INTERRUPTED_TOPIC
        stopped = [event for event in events if event.name == "playback.interrupted"][0]
        assert stopped.related_turn_id == next_turn.turn_id
        assert stopped.submitted_audio_ms == 20
        assert stopped.estimated_played_ms == 10

    asyncio.run(check())


def test_room_disconnect_and_hard_timeout_cancel_operation(monkeypatch):
    pytest.importorskip("livekit.rtc")
    from voiceresolve.live import transport

    class Receiver:
        reply_completed = False
        complete = False
        _streaming = False

        async def close(self):
            pass

    class Room:
        def __init__(self):
            self.handlers = {}
            self.closed = False

        def on(self, name):
            def register(callback):
                self.handlers[name] = callback
                return callback
            return register

        async def connect(self, url, token):
            pass

        async def disconnect(self):
            self.closed = True

    monkeypatch.setattr(transport, "join_token", lambda *args: "token")

    async def check(disconnect):
        room = Room()
        cancelled = asyncio.Event()

        async def operation():
            try:
                if disconnect:
                    room.handlers["participant_disconnected"](SimpleNamespace(identity="user"))
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        settings = SimpleNamespace(url="ws://127.0.0.1:7880")
        with pytest.raises(RuntimeError if disconnect else TimeoutError):
            await transport._run_session(settings, RoomScope("tenant", "test"), "worker",
                                         Receiver(), room, operation, 0.03)
        assert cancelled.is_set() and room.closed

    asyncio.run(check(True))
    asyncio.run(check(False))


def test_native_whisper_cancellation_does_not_start_stale_queued_decode(monkeypatch):
    import threading
    from voiceresolve.providers.whisper import WhisperSTT

    async def check():
        provider = WhisperSTT(Settings())
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        calls = []

        def decode(audio, beam_size):
            calls.append(beam_size)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)
            return Transcript("answer", "en")

        monkeypatch.setattr(provider, "_transcribe", decode)
        turn = Session().new_turn()
        first = asyncio.create_task(provider.transcribe_partial(AUDIO, turn))
        await started.wait()
        first.cancel()
        queued = asyncio.create_task(provider.transcribe(AUDIO, turn))
        await asyncio.sleep(0.01)
        queued.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await queued
            assert calls == [1]
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await provider.transcribe(AUDIO, turn)).text == "answer"
        assert calls == [1, 5]

    asyncio.run(check())


def test_audio_in_flight_is_invalidated_and_never_emits_first_frame():
    pytest.importorskip("livekit.rtc")
    from voiceresolve.live.transport import StreamingPublisher

    async def check():
        started = asyncio.Event()
        release = asyncio.Event()
        events = []

        class Source:
            queued_duration = 0

            async def capture_frame(self, frame):
                started.set()
                await release.wait()

            def clear_queue(self):
                pass

        sink = StreamingPublisher(SimpleNamespace(), Session().new_turn(), events.append, 0)
        sink.source = Source()
        task = asyncio.create_task(sink.send(AUDIO))
        await started.wait()
        sink.invalidate(interrupted=True)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sink.submitted_samples == 0
        assert [event.name for event in events] == ["playback.interrupted"]

    asyncio.run(check())
