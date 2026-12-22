import asyncio
import json

import httpx
import pytest

from voiceresolve.config import Settings
from voiceresolve.context import Conversation
from voiceresolve.contracts import Audio, Message, Session, Transcript
from voiceresolve.live.incremental import IncrementalSTT
from voiceresolve.live.streaming import SentenceChunker, stream_speech
from voiceresolve.providers.ollama import LLMError, OllamaLLM


MESSAGES = (Message("system", "Be concise"), Message("user", "Hello"))
AUDIO = Audio(bytes(32000), 16000)


def _mock_stream(monkeypatch, response):
    client = httpx.AsyncClient

    def handler(request):
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b", "size": 100}]})
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert payload["stream"] is True
        return response

    def factory(**kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _ndjson(*rows):
    return httpx.Response(200, text="\n".join(json.dumps(row) for row in rows))


def test_ollama_stream_emits_deltas_and_requires_done(monkeypatch):
    response = _ndjson(
        {"message": {"content": "Hello"}, "done": False},
        {"message": {"content": " there."}, "done": False},
        {"message": {"content": ""}, "done": True},
    )
    _mock_stream(monkeypatch, response)

    async def check():
        return [delta async for delta in OllamaLLM(Settings()).stream_generate(MESSAGES, Session().new_turn())]

    assert asyncio.run(check()) == ["Hello", " there."]


@pytest.mark.parametrize("response,match", [
    (_ndjson({"message": {"content": "partial"}, "done": False}), "before completion"),
    (_ndjson({"message": {"content": ""}, "done": True}), "empty reply"),
    (_ndjson({"error": "secret details", "done": False}), "reported an error"),
    (httpx.Response(200, text="invalid json"), "invalid response"),
    (httpx.Response(302, headers={"Location": "https://example.com"}), "HTTP 302"),
    (httpx.Response(503), "HTTP 503"),
])
def test_ollama_stream_failure(monkeypatch, response, match):
    _mock_stream(monkeypatch, response)

    async def check():
        return [delta async for delta in OllamaLLM(Settings()).stream_generate(MESSAGES, Session().new_turn())]

    with pytest.raises(LLMError, match=match) as error:
        asyncio.run(check())
    assert "secret details" not in str(error.value)


def test_sentence_chunker_handles_split_tokens_decimals_and_hindi():
    chunker = SentenceChunker()
    assert chunker.push("Dr. Rao owes 3.") == []
    assert chunker.push("14 rupees. धन्यवाद। ") == ["Dr. Rao owes 3.14 rupees.", "धन्यवाद।"]
    assert chunker.push("Final sentence?") == []
    assert chunker.finish() == ["Final sentence?"]


def test_sentence_chunker_limits_unpunctuated_sentence():
    chunker = SentenceChunker(40)
    text = "word " * 40
    chunks = chunker.push(text) + chunker.finish()
    assert all(0 < len(chunk) <= 40 for chunk in chunks)
    assert " ".join(chunks).split() == text.split()


def test_incremental_transcriber_is_bounded_and_emits_before_final():
    async def check():
        release = asyncio.Event()
        events = []
        calls = []
        turn = Session().new_turn()

        class STT:
            async def transcribe_partial(self, audio, current_turn):
                calls.append((audio.duration_seconds, current_turn))
                await release.wait()
                return Transcript("tentative", "en")

            async def transcribe(self, audio, current_turn):
                raise AssertionError("Partial path should be used")

        class Detector:
            captured_samples = 16000

            def snapshot(self):
                return Audio(bytes(self.captured_samples * 2), 16000)

        detector = Detector()
        partial = IncrementalSTT(STT(), turn, events.append, 1000)
        partial.observe(detector)
        await asyncio.sleep(0)
        detector.captured_samples = 48000
        partial.observe(detector)
        assert len(calls) == 1
        release.set()
        await partial.finish()
        assert events[0].name == "stt.partial"
        assert events[0].transcript.text == "tentative"
        assert events[0].audio_offset_ms == 1000
        assert events[0].turn == turn
        partial.observe(detector)
        assert len(calls) == 1

    asyncio.run(check())


def test_partial_failure_is_nonfatal():
    async def check():
        events = []

        class STT:
            async def transcribe(self, audio, turn):
                raise RuntimeError("private")

        class Detector:
            captured_samples = 16000

            def snapshot(self):
                return AUDIO

        partial = IncrementalSTT(STT(), Session().new_turn(), events.append, 1000)
        partial.observe(Detector())
        await partial.finish()
        assert events[0].name == "stt.partial_failed"
        assert "private" not in str(events[0])

    asyncio.run(check())


def test_stream_speech_overlaps_generation_synthesis_and_delivery():
    async def check():
        first_audio = asyncio.Event()
        events = []
        chunks = []
        spoken = []

        class LLM:
            async def stream_generate(self, messages, turn):
                yield "First sentence. "
                # This deadlocks if the first sentence is held until generation completes.
                await first_audio.wait()
                yield "Second sentence! "

        class TTS:
            async def synthesize(self, text, turn):
                spoken.append(text)
                return Audio(bytes(320), 16000)

        async def deliver(audio):
            chunks.append(audio)
            first_audio.set()

        turn = Session().new_turn()
        async with asyncio.timeout(2):
            reply, audio = await stream_speech(
                LLM(), TTS(), MESSAGES, turn, events.append, deliver,
                max_seconds=2, queue_size=1,
            )
        assert reply == "First sentence. Second sentence!"
        assert spoken == ["First sentence.", "Second sentence!"]
        assert len(chunks) == 2 and audio.pcm == b"".join(chunk.pcm for chunk in chunks)
        names = [event.name for event in events]
        assert names.index("tts.first_audio") < names.index("llm.completed")
        assert [event.chunk_index for event in events if event.name == "tts.chunk_completed"] == [1, 2]
        assert all(event.turn == turn for event in events)

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["llm", "tts", "deliver"])
def test_streaming_failure_does_not_commit_conversation_history(stage):
    async def check():
        events = []
        conversation = Conversation(Session(), "system")

        class STT:
            async def transcribe(self, audio, turn):
                return Transcript("authoritative final", "en")

        class LLM:
            async def stream_generate(self, messages, turn):
                assert messages[-1].content == "authoritative final"
                yield "First. "
                if stage == "llm":
                    raise RuntimeError("stream failed")
                yield "Second."

        class TTS:
            async def synthesize(self, text, turn):
                if stage == "tts":
                    raise RuntimeError("TTS failed")
                return Audio(bytes(320), 16000)

        async def deliver(audio):
            if stage == "deliver":
                raise RuntimeError("delivery failed")

        before = conversation.messages
        with pytest.raises(RuntimeError):
            await conversation.voice_reply(AUDIO, STT(), LLM(), TTS(), events.append, on_audio=deliver)
        assert conversation.messages == before
        assert events[-1].name == "turn.failed"
        assert len([event for event in events if event.name == "stt.final"]) == 1

    asyncio.run(check())


@pytest.mark.parametrize("key,value", [
    ("VOICE_STT_PARTIAL_INTERVAL_MS", "0"),
    ("VOICE_LLM_SENTENCE_MAX_CHARS", "0"),
    ("VOICE_TTS_CHUNK_QUEUE_SIZE", "0"),
])
def test_streaming_settings_reject_invalid_limits(key, value):
    with pytest.raises(ValueError):
        Settings.from_env({key: value})


def test_streaming_receiver_stops_on_authenticated_completion_even_without_sdk_eos(monkeypatch):
    rtc = pytest.importorskip("livekit.rtc")
    from types import SimpleNamespace
    from voiceresolve.live.transport import AudioReceiver, REPLY_COMPLETE_TOPIC

    async def check():
        class Room:
            def __init__(self):
                self.handlers = {}

            def on(self, event, callback):
                self.handlers[event] = callback

            def off(self, event, callback):
                del self.handlers[event]

        ready = asyncio.Event()

        class Stream:
            async def __aiter__(self):
                yield SimpleNamespace(frame=rtc.AudioFrame(bytes(640), 16000, 1, 320))
                ready.set()
                await asyncio.Event().wait()

            async def aclose(self):
                pass

        monkeypatch.setattr(rtc.AudioStream, "from_track", lambda **kwargs: Stream())
        room = Room()
        receiver = AudioReceiver(room, "worker", "reply", 1, allow_stream=True)
        track = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO)
        publication = SimpleNamespace(name="reply-stream", source=rtc.TrackSource.SOURCE_MICROPHONE,
                                      sid="test")
        worker = SimpleNamespace(identity="worker")
        room.handlers["track_subscribed"](track, publication, worker)
        receiving = asyncio.create_task(receiver.receive())
        await ready.wait()
        packet = SimpleNamespace(participant=SimpleNamespace(identity="user"), topic=REPLY_COMPLETE_TOPIC,
                                 data=b"test", kind=rtc.DataPacketKind.KIND_RELIABLE)
        room.handlers["data_received"](packet)
        assert not receiver.reply_completed
        packet.participant = worker
        packet.data = b"wrong"
        room.handlers["data_received"](packet)
        assert not receiver.reply_completed
        packet.data = b"test"
        room.handlers["data_received"](packet)
        assert receiver.reply_completed
        room.handlers["track_unsubscribed"](track, publication, worker)
        async with asyncio.timeout(1):
            audio = await receiving
            await receiver.wait_for_end()
        assert audio.pcm == bytes(640)
        await receiver.close()

    asyncio.run(check())


def test_sentence_chunker_handles_hindi_without_whitespace():
    chunker = SentenceChunker()
    assert chunker.push("नमस्ते।आप कैसे हैं?") == ["नमस्ते।"]
    assert chunker.finish() == ["आप कैसे हैं?"]


def test_offline_stream_cli(monkeypatch, tmp_path, capsys):
    import sys
    from voiceresolve.__main__ import main
    from voiceresolve.audio import write_wav, read_wav
    from voiceresolve.providers import ollama, platform, whisper

    class STT:
        async def transcribe(self, audio, turn):
            return Transcript("hello", "en")

    class LLM:
        async def stream_generate(self, messages, turn):
            yield "Hello! "
            yield "How can I help?"

    class TTS:
        async def synthesize(self, text, turn):
            return Audio(bytes(320), 16000)

    monkeypatch.setattr(whisper, "WhisperSTT", lambda settings: STT())
    monkeypatch.setattr(ollama, "OllamaLLM", lambda settings: LLM())
    monkeypatch.setattr(platform, "PlatformTTS", lambda settings: TTS())
    input_path = tmp_path / "input.wav"
    write_wav(input_path, AUDIO)
    monkeypatch.setattr(sys, "argv", ["voiceresolve", "voice", str(input_path), "--stream",
                                     "--output-dir", str(tmp_path)])
    main()
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["text"] == "Hello! How can I help?"
    from pathlib import Path
    assert read_wav(Path(result["output"])).pcm == bytes(640)
    events = [json.loads(line) for line in output.err.splitlines()]
    assert len([e for e in events if e["name"] == "tts.chunk_completed"]) == 2
