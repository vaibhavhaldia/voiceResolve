import asyncio
from dataclasses import replace

import numpy as np
import pytest

from voiceresolve.audio import normalize
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio
from voiceresolve.live.media import (
    FRAME_SAMPLES, FrameBuffer, MediaOverflowError, PCMFramer, audio_frames,
)
from voiceresolve.live.vad import NoSpeechError, SileroVAD, SpeechEndpoint, WINDOW_SAMPLES, detect_endpoint


def test_frame_reassembly_preserves_order_and_partial_tail():
    pcm = np.arange(1001, dtype="<i2").tobytes()
    framer = PCMFramer()
    frames = []
    for part in (pcm[:18], pcm[18:738], pcm[738:]):
        frames.extend(framer.push(part))
    frames.append(framer.finish())
    assert [len(frame) // 2 for frame in frames] == [320, 320, 320, 41]
    assert b"".join(frames) == pcm
    assert framer.finish() == b""
    with pytest.raises(ValueError, match="sample"):
        list(framer.push(b"x"))


@pytest.mark.parametrize("sample_rate,channels", [(48000, 2), (44100, 1), (8000, 1)])
def test_normalization_and_frames(sample_rate, channels):
    n = sample_rate // 10 + 5
    data = np.tile(np.arange(n, dtype="<i2").reshape(-1, 1), (1, channels))
    audio = Audio(data.tobytes(), sample_rate, channels)
    frames = list(audio_frames(audio))
    assert all(len(frame) == FRAME_SAMPLES * 2 for frame in frames[:-1])
    assert b"".join(frames) == normalize(audio).pcm
    assert abs(len(b"".join(frames)) / 32000 - audio.duration_seconds) <= 1 / 16000
    padded = list(audio_frames(audio, pad=True))
    assert all(len(frame) == FRAME_SAMPLES * 2 for frame in padded)
    assert b"".join(padded).startswith(normalize(audio).pcm)


def test_frame_buffer_order_high_watermark_and_close():
    async def check():
        buffer = FrameBuffer(2)
        waiter = asyncio.create_task(buffer.get())
        await asyncio.sleep(0)
        buffer.put(b"\x01\x00")
        assert await waiter == b"\x01\x00"
        buffer.put(b"\x02\x00")
        buffer.put(b"\x03\x00")
        buffer.close()
        assert buffer.high_watermark == 2
        assert await buffer.get() == b"\x02\x00"
        assert await buffer.get() == b"\x03\x00"
        assert await buffer.get() is None

    asyncio.run(check())


def test_frame_buffer_overflow_fails_current_turn():
    async def check():
        buffer = FrameBuffer(1)
        buffer.put(bytes(640))
        with pytest.raises(MediaOverflowError):
            buffer.put(bytes(640))
        assert buffer.high_watermark == 1
        with pytest.raises(MediaOverflowError):
            await buffer.get()

    asyncio.run(check())


def _window(value):
    return np.full(WINDOW_SAMPLES, value, dtype="<i2").tobytes()


def _predict(pcm):
    return 0.9 if np.frombuffer(pcm, dtype="<i2")[0] else 0.05


def _settings(**kwargs):
    return replace(Settings(), vad_min_speech_ms=64, vad_silence_ms=96,
                   vad_pre_roll_ms=64, **kwargs)


def test_endpoint_ignores_brief_spike_and_short_pause():
    starts = []
    detector = SpeechEndpoint(_settings(), _predict, starts.append)
    values = [0, 1, 0, 0, 1, 1, 1, 0, 0, 1, 1, 0, 0, 0]
    result = None
    for value in values:
        result = detector.push(_window(value))
    assert starts == [128.0]
    assert result.reason == "silence"
    assert result.speech_start_ms == 128
    assert result.speech_end_ms == 352
    assert result.endpoint_ms == 448
    assert result.audio.duration_seconds == pytest.approx(0.384)
    assert detector.finish() == result
    with pytest.raises(RuntimeError, match="finished"):
        detector.push(_window(0))


@pytest.mark.parametrize("values", [[0] * 10, [0, 1, 0, 0]])
def test_endpoint_rejects_silence_and_short_speech(values):
    detector = SpeechEndpoint(_settings(), _predict)
    for value in values:
        assert detector.push(_window(value)) is None
    with pytest.raises(NoSpeechError):
        detector.finish()


def test_endpoint_flushes_partial_final_frame_without_inventing_audio_time():
    detector = SpeechEndpoint(_settings(), _predict)
    pcm = _window(1) * 3 + b"\x01\x00" * 100
    for offset in range(0, len(pcm), 640):
        assert detector.push(pcm[offset:offset + 640]) is None
    result = detector.finish()
    assert result.reason == "track_end"
    assert result.audio.pcm == pcm
    assert result.endpoint_ms == pytest.approx((3 * 512 + 100) / 16)


def test_endpoint_max_duration_bounds_capture():
    detector = SpeechEndpoint(_settings(vad_max_utterance_seconds=1), _predict)
    for _ in range(100):
        result = detector.push(_window(1))
        if result:
            break
    assert result.reason == "max_duration"
    assert result.audio.duration_seconds == 1
    assert result.speech_end_ms == 1000
    assert result.endpoint_ms >= 1000


def test_silero_real_model_state_isolation_and_silence():
    vad1, vad2 = SileroVAD(), SileroVAD()
    rng = np.random.default_rng(17)
    window = rng.integers(-10000, 10000, size=WINDOW_SAMPLES, dtype=np.int16).tobytes()
    first = vad1(window)
    vad1(window)
    assert vad2(window) == pytest.approx(first)
    assert 0 <= first <= 1
    with pytest.raises(NoSpeechError):
        detect_endpoint(Audio(bytes(32000), 16000), Settings())


@pytest.mark.parametrize("key,value", [
    ("VOICE_MEDIA_BUFFER_FRAMES", "0"),
    ("VOICE_VAD_THRESHOLD", "nan"),
    ("VOICE_VAD_THRESHOLD", "1.2"),
    ("VOICE_VAD_MIN_SPEECH_MS", "0"),
    ("VOICE_VAD_SILENCE_MS", "0"),
    ("VOICE_VAD_PRE_ROLL_MS", "-1"),
    ("VOICE_VAD_MAX_UTTERANCE_SECONDS", "0"),
])
def test_media_vad_settings_reject_invalid_values(key, value):
    with pytest.raises(ValueError):
        Settings.from_env({key: value})


def test_settings_accept_valid_media_vad_values():
    settings = Settings.from_env({
        "VOICE_MEDIA_BUFFER_FRAMES": "25", "VOICE_VAD_THRESHOLD": "0.65",
        "VOICE_VAD_SILENCE_MS": "640",
    })
    assert (settings.media_buffer_frames, settings.vad_threshold, settings.vad_silence_ms) == (25, 0.65, 640)


def test_live_receiver_overflow_is_reported_instead_of_truncating_audio(monkeypatch):
    rtc = pytest.importorskip("livekit.rtc")
    from types import SimpleNamespace
    from voiceresolve.live.transport import AudioReceiver

    async def check():
        class Room:
            def __init__(self):
                self.handlers = {}

            def on(self, event, callback):
                self.handlers[event] = callback

            def off(self, event, callback):
                del self.handlers[event]

        class Stream:
            async def __aiter__(self):
                for _ in range(3):
                    yield SimpleNamespace(frame=rtc.AudioFrame(bytes(640), 16000, 1, 320))

            async def aclose(self):
                pass

        monkeypatch.setattr(rtc.AudioStream, "from_track", lambda **kwargs: Stream())
        room = Room()
        receiver = AudioReceiver(room, "user", "utterance", 1, buffer_frames=1)
        track = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO)
        publication = SimpleNamespace(name="utterance-960", source=rtc.TrackSource.SOURCE_MICROPHONE,
                                      sid="test")
        room.handlers["track_subscribed"](track, publication, SimpleNamespace(identity="user"))
        with pytest.raises(MediaOverflowError):
            await receiver.receive()
        assert not receiver.complete
        await receiver.close()

    asyncio.run(check())
