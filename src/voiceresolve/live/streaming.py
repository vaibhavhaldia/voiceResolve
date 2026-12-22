"""Streaming text-to-sentence-to-audio pipeline with bounded queues."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
import re
from time import perf_counter

from ..audio import normalize
from ..contracts import Audio, Event, LLMProvider, Message, TTSProvider, Turn
from .media import SAMPLE_RATE


class SentenceChunker:
    """Collect deltas, preserving sentence order and bounding unpunctuated text."""

    _boundary = re.compile(r'[.!?।॥…]+["\'”’)]*(?=\s)|[!?।॥…]+["\'”’)]*(?=[^.!?।॥…\s"\'”’)])')
    _abbreviation = re.compile(r"(?:\b(?:mr|mrs|ms|dr|prof|sr|jr|vs|etc)|\b[A-Za-z])\.$", re.I)

    def __init__(self, max_chars: int = 200) -> None:
        if max_chars <= 0:
            raise ValueError("Sentence size must be positive")
        self.max_chars = max_chars
        self.pending = ""

    def push(self, text: str) -> list[str]:
        self.pending += text
        chunks = []
        while self.pending:
            boundary = next((
                match.end() for match in self._boundary.finditer(self.pending)
                if not self._abbreviation.search(self.pending[:match.end()])
            ), None)
            if boundary is not None and boundary <= self.max_chars:
                cut = boundary
            elif len(self.pending) > self.max_chars:
                split = self.pending.rfind(" ", 0, self.max_chars + 1)
                cut = split if split > self.max_chars // 2 else self.max_chars
            else:
                break
            chunk = self.pending[:cut].strip()
            self.pending = self.pending[cut:].lstrip()
            if chunk:
                chunks.append(chunk)
        return chunks

    def finish(self) -> list[str]:
        text = self.pending.strip()
        self.pending = ""
        return [text] if text else []


async def _deltas(provider: LLMProvider, messages: tuple[Message, ...], turn: Turn):
    stream = getattr(provider, "stream_generate", None)
    if stream is None:
        yield await provider.generate(messages, turn)
    else:
        async with aclosing(stream(messages, turn)) as tokens:
            async for token in tokens:
                yield token


async def stream_speech(
    llm: LLMProvider, tts: TTSProvider, messages: tuple[Message, ...], turn: Turn,
    emit: Callable[[Event], None], on_audio: Callable[[Audio], Awaitable[None]],
    *, max_seconds: float, max_chars: int = 200, queue_size: int = 3,
) -> tuple[str, Audio]:
    if queue_size <= 0 or max_seconds <= 0:
        raise ValueError("Streaming queue size and duration must be positive")
    sentences: asyncio.Queue[str | None] = asyncio.Queue(queue_size)
    audio_chunks: asyncio.Queue[Audio | None] = asyncio.Queue(queue_size)
    reply_parts: list[str] = []
    pcm = bytearray()
    chunker = SentenceChunker(max_chars)

    async def generate() -> None:
        started = perf_counter()
        emit(Event(turn, "llm.started"))
        first = True
        index = 0
        total_chars = 0

        async def queue_sentence(sentence: str) -> None:
            nonlocal index
            index += 1
            emit(Event(turn, "llm.sentence", (perf_counter() - started) * 1000, chunk_index=index))
            await sentences.put(sentence)

        try:
            async with aclosing(_deltas(llm, messages, turn)) as tokens:
                async for delta in tokens:
                    if not isinstance(delta, str):
                        raise ValueError("LLM delta must be text")
                    total_chars += len(delta)
                    if total_chars > 16000:
                        raise ValueError("LLM reply exceeded the permitted size")
                    reply_parts.append(delta)
                    if first and delta.strip():
                        first = False
                        emit(Event(turn, "llm.first_token", (perf_counter() - started) * 1000))
                    for sentence in chunker.push(delta):
                        await queue_sentence(sentence)
            if first:
                raise ValueError("LLM returned an empty reply")
            for sentence in chunker.finish():
                await queue_sentence(sentence)
            await sentences.put(None)
            emit(Event(turn, "llm.completed", (perf_counter() - started) * 1000))
        except BaseException as error:
            emit(Event(turn, "llm.failed", (perf_counter() - started) * 1000, type(error).__name__))
            raise

    async def synthesize() -> None:
        started = None
        index = 0
        try:
            while (sentence := await sentences.get()) is not None:
                if started is None:
                    started = perf_counter()
                    emit(Event(turn, "tts.started"))
                index += 1
                chunk_started = perf_counter()
                emit(Event(turn, "tts.chunk_started", chunk_index=index))
                audio = normalize(await tts.synthesize(sentence, turn), SAMPLE_RATE)
                if not 0 < audio.duration_seconds or len(pcm) + len(audio.pcm) > max_seconds * SAMPLE_RATE * 2:
                    raise ValueError("Speech duration is outside the permitted range")
                pcm.extend(audio.pcm)
                emit(Event(turn, "tts.chunk_completed", (perf_counter() - chunk_started) * 1000,
                           chunk_index=index))
                if index == 1:
                    emit(Event(turn, "tts.first_audio", (perf_counter() - started) * 1000))
                await audio_chunks.put(audio)
            if started is None:
                raise ValueError("No sentences to synthesize")
            await audio_chunks.put(None)
            emit(Event(turn, "tts.completed", (perf_counter() - started) * 1000))
        except BaseException as error:
            if started is not None:
                emit(Event(turn, "tts.failed", (perf_counter() - started) * 1000, type(error).__name__))
            raise

    async def deliver() -> None:
        while (audio := await audio_chunks.get()) is not None:
            await on_audio(audio)

    tasks = [asyncio.create_task(stage()) for stage in (generate, synthesize, deliver)]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return "".join(reply_parts).strip(), Audio(bytes(pcm), SAMPLE_RATE)
