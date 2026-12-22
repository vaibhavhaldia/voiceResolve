"""Stateful local Silero VAD and single-utterance endpoint detection."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import as_file, files
from math import ceil, isfinite

import numpy as np

from ..config import Settings
from ..contracts import Audio
from .media import PCMFramer, SAMPLE_RATE, audio_frames

WINDOW_SAMPLES = 512
CONTEXT_SAMPLES = 64


@lru_cache(maxsize=1)
def _silero_session():
    import onnxruntime

    onnxruntime.disable_telemetry_events()
    model = files("faster_whisper.assets").joinpath("silero_vad_v6.onnx")
    options = onnxruntime.SessionOptions()
    options.inter_op_num_threads = 1
    options.intra_op_num_threads = 1
    options.log_severity_level = 3
    with as_file(model) as path:
        return onnxruntime.InferenceSession(
            str(path), sess_options=options, providers=["CPUExecutionProvider"],
        )


class SileroVAD:
    """Each stream owns its recurrent states and preceding audio context."""

    def __init__(self) -> None:
        self.session = _silero_session()
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros_like(self._h)
        self._context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)

    def __call__(self, pcm: bytes) -> float:
        if len(pcm) != WINDOW_SAMPLES * 2:
            raise ValueError("Silero VAD requires exactly 512 mono PCM16 samples")
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        window = np.concatenate((self._context, samples))[None, :]
        output, self._h, self._c = self.session.run(
            None, {"input": window, "h": self._h, "c": self._c},
        )
        self._context = samples[-CONTEXT_SAMPLES:].copy()
        return float(output.item())


@dataclass(frozen=True)
class Endpoint:
    audio: Audio
    speech_start_ms: float
    speech_end_ms: float
    endpoint_ms: float
    reason: str


class NoSpeechError(ValueError):
    """The input completed without a confirmed speech segment."""


class SpeechEndpoint:
    """Detect one utterance while retaining only pre-roll and bounded speech PCM."""

    def __init__(
        self, settings: Settings, predict: Callable[[bytes], float] | None = None,
        on_start: Callable[[float], None] = lambda _: None,
    ) -> None:
        self.predict = predict if predict is not None else SileroVAD()
        self.on_start = on_start
        self.threshold = settings.vad_threshold
        self.silence_threshold = max(0.01, self.threshold - 0.15)
        self.min_speech = settings.vad_min_speech_ms * SAMPLE_RATE / 1000
        self.min_silence = settings.vad_silence_ms * SAMPLE_RATE / 1000
        self.max_samples = min(settings.vad_max_utterance_seconds, settings.max_call_seconds) * SAMPLE_RATE
        self._pre_roll = deque(maxlen=ceil(settings.vad_pre_roll_ms * SAMPLE_RATE / 1000 / WINDOW_SAMPLES))
        self._candidate: list[bytes] = []
        self._candidate_samples = 0
        self._speech = bytearray()
        self._framer = PCMFramer(WINDOW_SAMPLES)
        self._offset = 0
        self._start: int | None = None
        self._capture_start = 0
        self._silence = 0
        self._result: Endpoint | None = None
        self._finished = False

    @property
    def bytes_until_window(self) -> int:
        return self._framer.frame_bytes - self._framer.pending_bytes

    @property
    def processed_samples(self) -> int:
        return self._offset

    @property
    def captured_samples(self) -> int:
        return len(self._speech) // 2

    def snapshot(self) -> Audio:
        return Audio(bytes(self._speech), SAMPLE_RATE)

    def push(self, pcm: bytes) -> Endpoint | None:
        if self._finished:
            raise RuntimeError("Endpoint detector is finished")
        for window in self._framer.push(pcm):
            result = self._consume(window)
            if result is not None:
                return result
        return None

    def finish(self) -> Endpoint:
        if self._result is not None:
            return self._result
        if self._finished:
            raise NoSpeechError("No speech detected")
        remainder = self._framer.finish()
        if remainder:
            result = self._consume(remainder)
            if result is not None:
                return result
        self._finished = True
        if self._start is None:
            raise NoSpeechError("No speech detected")
        return self._end("track_end")

    def _consume(self, window: bytes) -> Endpoint | None:
        samples = len(window) // 2
        padded = window + bytes(WINDOW_SAMPLES * 2 - len(window))
        probability = self.predict(padded)
        if not isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError("Invalid VAD probability")
        self._offset += samples

        if self._start is None:
            if probability < self.threshold:
                self._pre_roll.extend(self._candidate)
                self._candidate.clear()
                self._candidate_samples = 0
                self._pre_roll.append(window)
                return None
            self._candidate.append(window)
            self._candidate_samples += samples
            if self._candidate_samples < self.min_speech:
                return None
            self._start = self._offset - self._candidate_samples
            candidate = b"".join(self._candidate)
            available = max(0, self.max_samples * 2 - len(candidate))
            pre_roll = b"".join(self._pre_roll)
            if available:
                pre_roll = pre_roll[-available:]
            else:
                pre_roll = b""
            self._capture_start = self._start - len(pre_roll) // 2
            self._speech.extend(pre_roll)
            self._speech.extend(candidate)
            self._candidate.clear()
            self._pre_roll.clear()
            self.on_start(self._start * 1000 / SAMPLE_RATE)
        else:
            self._speech.extend(window)
            if probability < self.silence_threshold:
                self._silence += samples
            else:
                self._silence = 0
        if len(self._speech) >= self.max_samples * 2:
            del self._speech[self.max_samples * 2:]
            return self._end("max_duration")
        if self._silence >= self.min_silence:
            return self._end("silence")
        return None

    def _end(self, reason: str) -> Endpoint:
        self._finished = True
        # Keep the end-of-turn decision time, but trim most trailing silence for STT.
        speech_end = min(self._offset - self._silence, self._capture_start + self.max_samples)
        if reason != "max_duration":
            trim = max(0, self._silence - SAMPLE_RATE // 10)
            if trim:
                del self._speech[-trim * 2:]
        self._result = Endpoint(
            Audio(bytes(self._speech), SAMPLE_RATE),
            self._start * 1000 / SAMPLE_RATE,
            speech_end * 1000 / SAMPLE_RATE,
            self._offset * 1000 / SAMPLE_RATE,
            reason,
        )
        return self._result


def detect_endpoint(audio: Audio, settings: Settings) -> Endpoint:
    detector = SpeechEndpoint(settings)
    for frame in audio_frames(audio):
        endpoint = detector.push(frame)
        if endpoint is not None:
            return endpoint
    return detector.finish()
