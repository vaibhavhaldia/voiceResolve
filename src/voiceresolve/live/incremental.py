"""Bounded prefix re-decoding during utterance capture."""

import asyncio
from collections.abc import Callable
from time import perf_counter

from ..contracts import Audio, Event, STTProvider, Turn
from .media import SAMPLE_RATE
from .vad import SpeechEndpoint


class IncrementalSTT:
    """At most one tentative decode in flight; final decode is authoritative."""

    def __init__(self, provider: STTProvider, turn: Turn, emit: Callable[[Event], None],
                 interval_ms: int) -> None:
        self.provider = provider
        self.turn = turn
        self.emit = emit
        self.interval = interval_ms * SAMPLE_RATE // 1000
        self.next_samples = self.interval
        self.task: asyncio.Task | None = None
        self.closed = False
        self.language: str | None = None

    def observe(self, detector: SpeechEndpoint) -> None:
        if self.closed or detector.captured_samples < self.next_samples:
            return
        if self.task is not None and not self.task.done():
            return
        self.next_samples = detector.captured_samples + self.interval
        self.task = asyncio.create_task(self._decode(detector.snapshot()))

    async def _decode(self, audio: Audio) -> None:
        started = perf_counter()
        try:
            decode = getattr(self.provider, "transcribe_partial", self.provider.transcribe)
            transcript = await decode(audio, self.turn)
            if transcript.text.strip():
                self.language = transcript.language
                self.emit(Event(self.turn, "stt.partial", (perf_counter() - started) * 1000,
                                audio_offset_ms=audio.duration_seconds * 1000,
                                transcript=transcript))
        except Exception as error:
            self.emit(Event(self.turn, "stt.partial_failed", (perf_counter() - started) * 1000,
                            type(error).__name__))

    async def finish(self) -> None:
        self.closed = True
        if self.task is not None:
            await self.task

    async def cancel(self) -> None:
        self.closed = True
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
