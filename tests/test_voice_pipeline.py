import asyncio
import json

import pytest

from voiceresolve.config import Settings
from voiceresolve.context import Conversation
from voiceresolve.contracts import Audio, Session, Transcript


class FakeSTT:
    def __init__(self, text="My reference is VR-4812"):
        self.text = text

    async def transcribe(self, audio, turn):
        assert audio.sample_rate == 16000
        assert audio.channels == 1
        return Transcript(self.text, "en")


class FakeLLM:
    async def generate(self, messages, turn):
        if messages[-1].content == "Recall my reference":
            return messages[-3].content
        return "Reference received"


class FakeTTS:
    async def synthesize(self, text, turn):
        return Audio(bytes(320), 16000)


def test_voice_pipeline_correlation_and_memory():
    async def check():
        conversation = Conversation(Session("tenant"), "system")
        audio = Audio(bytes(48000 * 4), 48000, 2)
        events = []
        first = await conversation.voice_reply(audio, FakeSTT(), FakeLLM(), FakeTTS(), events.append)
        second = await conversation.voice_reply(
            audio, FakeSTT("Recall my reference"), FakeLLM(), FakeTTS(), events.append
        )
        names = [
            "turn.started", "stt.started", "stt.completed", "llm.started",
            "llm.completed", "tts.started", "tts.completed", "turn.completed",
        ]
        assert [event.name for event in events] == names * 2
        assert all(event.turn == first.turn for event in events[:8])
        assert all(event.turn == second.turn for event in events[8:])
        assert first.turn.session_id == second.turn.session_id
        assert first.turn.turn_id != second.turn.turn_id
        assert first.turn.trace_id != second.turn.trace_id
        assert all(event.elapsed_ms >= 0 for event in events if event.name.endswith("completed"))
        assert first.audio.duration_seconds > 0
        assert second.text == "My reference is VR-4812"

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["stt", "llm", "tts"])
def test_voice_pipeline_stage_failure(stage):
    class Failure:
        async def fail(self, *args):
            raise RuntimeError("private content")

        transcribe = generate = synthesize = fail

    async def check():
        conversation = Conversation(Session(), "system")
        audio = Audio(bytes(32000), 16000)
        await conversation.voice_reply(audio, FakeSTT(), FakeLLM(), FakeTTS(), lambda event: None)
        before = conversation.messages
        providers = {"stt": FakeSTT(), "llm": FakeLLM(), "tts": FakeTTS()}
        providers[stage] = Failure()
        events = []
        with pytest.raises(RuntimeError):
            await conversation.voice_reply(audio, **providers, emit=events.append)
        expected = ["turn.started"]
        for name in ("stt", "llm", "tts"):
            expected.extend([f"{name}.started", f"{name}.failed" if name == stage else f"{name}.completed"])
            if name == stage:
                break
        assert [event.name for event in events] == [*expected, "turn.failed"]
        assert all(event.turn == events[0].turn for event in events)
        assert "private content" not in str(events)
        assert conversation.messages == before

    asyncio.run(check())


def test_empty_transcription_stops_before_generation():
    events = []
    conversation = Conversation(Session(), "system")
    with pytest.raises(ValueError, match="empty"):
        asyncio.run(conversation.voice_reply(
            Audio(bytes(32000), 16000), FakeSTT(" "), FakeLLM(), FakeTTS(), events.append
        ))
    assert [event.name for event in events] == [
        "turn.started", "stt.started", "stt.completed", "turn.failed",
    ]


@pytest.mark.parametrize("key,value", [
    ("VOICE_STT_PROVIDER", "hosted"), ("VOICE_LLM_PROVIDER", "hosted"),
    ("VOICE_TTS_PROVIDER", "hosted"), ("VOICE_LLM_BASE_URL", "http://8.8.8.8:11434"),
    ("VOICE_LLM_BASE_URL", "http://127.0.0.1:11434/api"),
    ("VOICE_LLM_BASE_URL", "http://localhost:0"),
])
def test_voice_cli_rejects_external_configuration(monkeypatch, key, value):
    import sys
    from voiceresolve.__main__ import main

    monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["voiceresolve", "voice", "/nonexistent.wav"])
    with pytest.raises(SystemExit, match="local"):
        main()


def test_localhost_uses_numeric_loopback():
    assert Settings(llm_base_url="http://localhost:11434").local_llm_origin == "http://127.0.0.1:11434"
    assert Settings(llm_base_url="http://[::1]:11434").local_llm_origin == "http://[::1]:11434"


def test_cli_voice_wav_and_microphone(monkeypatch, tmp_path, capsys):
    import sys
    from voiceresolve.__main__ import main
    from voiceresolve.audio import read_wav, write_wav
    from voiceresolve import audio
    from voiceresolve.providers import ollama, platform, whisper

    monkeypatch.setattr(whisper, "WhisperSTT", lambda settings: FakeSTT())
    monkeypatch.setattr(ollama, "OllamaLLM", lambda settings: FakeLLM())
    monkeypatch.setattr(platform, "PlatformTTS", lambda settings: FakeTTS())
    source = tmp_path / "input.wav"
    samples = Audio(bytes(32000), 16000)
    write_wav(source, samples)
    played = []
    monkeypatch.setattr(audio, "record", lambda *args, **kwargs: samples)
    monkeypatch.setattr(audio, "play", played.append)
    for args in ([str(source), str(source)], ["--mic", "--turns", "2"]):
        monkeypatch.setattr(sys, "argv", [
            "voiceresolve", "voice", *args, "--output-dir", str(tmp_path), "--play",
        ])
        main()
        output = capsys.readouterr()
        replies = [json.loads(line) for line in output.out.splitlines()]
        events = [json.loads(line) for line in output.err.splitlines() if line.startswith("{")]
        playback = [event for event in events if event["name"].startswith("playback.")]
        assert [event["name"] for event in playback] == [
            "playback.started", "playback.completed", "playback.started", "playback.completed",
        ]
        assert playback[0]["turn"] == replies[0]["turn"]
        assert playback[2]["turn"] == replies[1]["turn"]
        assert playback[1]["elapsed_ms"] >= 0
        assert len(replies) == 2
        assert replies[0]["turn"]["session_id"] == replies[1]["turn"]["session_id"]
        assert replies[0]["turn"]["turn_id"] != replies[1]["turn"]["turn_id"]
        assert all(read_wav(reply["output"]).duration_seconds > 0 for reply in replies)
    assert len(played) == 4
