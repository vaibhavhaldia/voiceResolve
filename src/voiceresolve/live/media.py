"""Normalized PCM frame assembly and a bounded asynchronous receive queue."""

import asyncio
from collections import deque
from collections.abc import Iterator

from ..audio import normalize
from ..contracts import Audio

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000


class PCMFramer:
    """Rechunk sample-aligned mono PCM without dropping or duplicating samples."""

    def __init__(self, samples_per_frame: int = FRAME_SAMPLES) -> None:
        if samples_per_frame <= 0:
            raise ValueError("Frame size must be positive")
        self.frame_bytes = samples_per_frame * 2
        self._remainder = bytearray()

    @property
    def pending_bytes(self) -> int:
        return len(self._remainder)

    def push(self, pcm: bytes) -> Iterator[bytes]:
        if len(pcm) % 2:
            raise ValueError("Incomplete PCM sample")
        view = memoryview(pcm)
        offset = 0
        while offset < len(view):
            size = min(self.frame_bytes - len(self._remainder), len(view) - offset)
            self._remainder.extend(view[offset:offset + size])
            offset += size
            if len(self._remainder) == self.frame_bytes:
                frame = bytes(self._remainder)
                self._remainder.clear()
                yield frame

    def finish(self, *, pad: bool = False) -> bytes:
        frame = bytes(self._remainder)
        self._remainder.clear()
        if pad and frame:
            frame += bytes(self.frame_bytes - len(frame))
        return frame


def audio_frames(audio: Audio, *, pad: bool = False) -> Iterator[bytes]:
    """Normalize an input clip once, then produce ordered 20 ms PCM frames."""
    framer = PCMFramer()
    yield from framer.push(normalize(audio, SAMPLE_RATE).pcm)
    remaining = framer.finish(pad=pad)
    if remaining:
        yield remaining


class MediaOverflowError(RuntimeError):
    """The receive consumer fell behind; the current turn cannot be trusted."""


class FrameBuffer:
    """Bounded FIFO with fail-fast overflow rather than silently dropping audio."""

    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("Buffer capacity must be positive")
        self.capacity = capacity
        self._frames: deque[bytes] = deque()
        self._ready = asyncio.Event()
        self._closed = False
        self._error: Exception | None = None
        self.high_watermark = 0

    def put(self, frame: bytes) -> None:
        if self._closed:
            raise RuntimeError("Media buffer is closed")
        if not 0 < len(frame) <= FRAME_SAMPLES * 2 or len(frame) % 2:
            raise ValueError("Invalid normalized PCM frame")
        if len(self._frames) == self.capacity:
            error = MediaOverflowError("Live audio receive buffer overflow")
            self.close(error)
            raise error
        self._frames.append(frame)
        self.high_watermark = max(self.high_watermark, len(self._frames))
        self._ready.set()

    def close(self, error: Exception | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        self._error = error
        self._ready.set()

    async def get(self) -> bytes | None:
        while not self._frames and not self._closed:
            self._ready.clear()
            await self._ready.wait()
        if self._error is not None:
            raise self._error
        if self._frames:
            return self._frames.popleft()
        return None
