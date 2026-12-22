"""Response ownership, truthful delay fillers and local worker admission."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import tempfile
from time import perf_counter

from ..audio import normalize
from ..contracts import Audio, Event, Turn
from .media import SAMPLE_RATE
from .worker import VoiceWorker


class SessionLimitError(RuntimeError):
    pass


class LiveTimeoutError(TimeoutError):
    def __init__(self, reason: str, turn: Turn):
        super().__init__(f"Live {reason} timeout")
        self.reason = reason
        self.turn = turn


@contextmanager
def session_slot(limit: int, directory: Path | None = None):
    """Limit concurrent local worker processes sharing the same configured slot count."""
    if limit <= 0:
        raise ValueError("Session limit must be positive")
    root = directory or Path(tempfile.gettempdir()) / f"voiceresolve-sessions-{os.getuid()}"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for index in range(limit):
        with (root / f"slot-{index}").open("a") as slot:
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            try:
                yield
            finally:
                fcntl.flock(slot, fcntl.LOCK_UN)
            return
    raise SessionLimitError("Maximum concurrent local voice sessions reached")


class ResponseOutput:
    """An ordered response sink; a filler can precede content but never interleave."""

    def __init__(self, worker: VoiceWorker, turn: Turn,
                 send: Callable[[Audio], Awaitable[None]]) -> None:
        self.worker = worker
        self.turn = turn
        self.send = send
        self.main_started = asyncio.Event()
        self.lock = asyncio.Lock()

    async def send_main(self, audio: Audio) -> None:
        self.main_started.set()
        async with self.lock:
            await self.send(audio)

    async def maybe_fill(self, language: Callable[[], str | None]) -> None:
        delay = self.worker.settings.live_filler_delay_ms
        if not delay:
            return
        try:
            await asyncio.wait_for(self.main_started.wait(), delay / 1000)
            return
        except TimeoutError:
            pass
        chosen = self.worker.settings.language
        if chosen == "auto":
            chosen = language() or "en"
        text = "एक क्षण, कृपया।" if chosen == "hi" else "One moment, please."
        started = perf_counter()
        self.worker.emit(Event(self.turn, "filler.started"))
        try:
            audio = normalize(await self.worker.tts.synthesize(text, self.turn), SAMPLE_RATE)
            async with self.lock:
                if self.main_started.is_set():
                    self.worker.emit(Event(self.turn, "filler.skipped", reason="reply_ready"))
                    return
                await self.send(audio)
            self.worker.emit(Event(self.turn, "filler.completed", (perf_counter() - started) * 1000))
        except Exception as error:
            self.worker.emit(Event(self.turn, "filler.failed", (perf_counter() - started) * 1000,
                                   type(error).__name__))
