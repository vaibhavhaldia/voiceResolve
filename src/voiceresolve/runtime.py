"""Shared transcription stage with correlation and elapsed-time events."""

from collections.abc import Callable
from time import perf_counter

from .contracts import Audio, Event, LLMProvider, Message, STTProvider, Transcript, TTSProvider, Turn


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


async def generate_reply(
    provider: LLMProvider, messages: tuple[Message, ...], turn: Turn,
    emit: Callable[[Event], None],
) -> str:
    started = perf_counter()
    emit(Event(turn, "llm.started"))
    try:
        result = await provider.generate(messages, turn)
    except BaseException as error:
        emit(Event(turn, "llm.failed", (perf_counter() - started) * 1000,
                   type(error).__name__))
        raise
    emit(Event(turn, "llm.completed", (perf_counter() - started) * 1000))
    return result



async def synthesize_reply(
    provider: TTSProvider, text: str, turn: Turn,
    emit: Callable[[Event], None],
) -> Audio:
    started = perf_counter()
    emit(Event(turn, "tts.started"))
    try:
        result = await provider.synthesize(text, turn)
    except BaseException as error:
        emit(Event(turn, "tts.failed", (perf_counter() - started) * 1000,
                   type(error).__name__))
        raise
    emit(Event(turn, "tts.completed", (perf_counter() - started) * 1000))
    return result
