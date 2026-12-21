import asyncio
import wave

import numpy as np
import pytest

from voiceresolve.audio import normalize, read_wav, write_wav
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Session, Transcript
from voiceresolve.providers.whisper import WhisperSTT
from voiceresolve.runtime import transcribe_turn


def test_sessions_and_turns():
    first = Session("tenant-a")
    second = Session("tenant-b")
    a, b, c = first.new_turn(), first.new_turn(), second.new_turn()
    assert a.session_id == b.session_id != c.session_id
    assert a.tenant_id == b.tenant_id == "tenant-a"
    assert c.tenant_id == "tenant-b"
    assert len({a.turn_id, b.turn_id, c.turn_id}) == 3
    assert len({a.trace_id, b.trace_id, c.trace_id}) == 3


def test_wav_round_trip_and_normalization(tmp_path):
    samples = np.full((48000, 2), 1234, dtype="<i2")
    original = Audio(samples.tobytes(), 48000, 2)
    path = tmp_path / "test.wav"
    write_wav(path, original)
    assert read_wav(path) == original
    normalized = normalize(original)
    assert normalized.channels == 1
    assert normalized.sample_rate == 16000
    assert normalized.duration_seconds == 1
    assert np.frombuffer(normalized.pcm, dtype="<i2")[8000] == 1234


def test_invalid_wav(tmp_path):
    path = tmp_path / "bad.wav"
    path.write_bytes(b"not audio")
    with pytest.raises(ValueError, match="Invalid PCM WAV"):
        read_wav(path)


def test_unsupported_sample_width(tmp_path):
    path = tmp_path / "8bit.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 1, 16000, 1, "NONE", "not compressed"))
        stream.writeframes(b"\x80")
    with pytest.raises(ValueError, match="16-bit"):
        read_wav(path)


def test_limits_and_alignment(tmp_path):
    with pytest.raises(ValueError, match="Incomplete"):
        Audio(b"x", 16000)
    path = tmp_path / "long.wav"
    write_wav(path, Audio(bytes(32000), 16000))
    with pytest.raises(ValueError, match="duration"):
        read_wav(path, max_seconds=0.5)
    with pytest.raises(ValueError, match="nonempty"):
        normalize(Audio(b"", 16000))


def test_fake_stt_events():
    class FakeSTT:
        async def transcribe(self, audio, turn):
            return Transcript("hello", "en")

    events = []
    turn = Session().new_turn()
    result = asyncio.run(transcribe_turn(
        FakeSTT(), Audio(bytes(32000), 16000), turn, events.append
    ))
    assert result.text == "hello"
    assert [event.name for event in events] == ["stt.started", "stt.completed"]
    assert all(event.turn == turn for event in events)
    assert events[-1].elapsed_ms >= 0


def test_failed_stt_event():
    class FailingSTT:
        async def transcribe(self, audio, turn):
            raise RuntimeError("private content")

    events = []
    with pytest.raises(RuntimeError):
        asyncio.run(transcribe_turn(
            FailingSTT(), Audio(bytes(32000), 16000), Session().new_turn(), events.append
        ))
    assert events[-1].name == "stt.failed"
    assert events[-1].error_type == "RuntimeError"
    assert "private content" not in str(events[-1])


def test_whisper_rejects_unnormalized_input():
    provider = WhisperSTT(Settings())
    with pytest.raises(ValueError, match="normalized"):
        asyncio.run(provider.transcribe(Audio(bytes(8), 48000, 2), Session().new_turn()))
