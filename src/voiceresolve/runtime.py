"""Shared transcription stage with correlation and elapsed-time events."""

from collections.abc import Callable
from time import perf_counter

from .contracts import Audio, Event, STTProvider, Transcript, Turn


async def transcribe_turn(
    provider: STTProvider, audio: Audio, turn: Turn,
    emit: Callable[[Event], None],
) -> Transcript:
    started = perf_counter()
    emit(Event(turn, "stt.started"))
    try:
        result = await provider.transcribe(audio, turn)
    except BaseException as error:
        emit(Event(turn, "stt.failed", (perf_counter() - started) * 1000,
                   type(error).__name__))
        raise
    emit(Event(turn, "stt.completed", (perf_counter() - started) * 1000))
    return result
