"""In-memory, session-scoped conversation history and voice turns."""

import asyncio
from collections.abc import Awaitable, Callable
from time import perf_counter

from .audio import normalize
from .contracts import (
    Audio, Event, LLMProvider, Message, Session, STTProvider, TTSProvider, Turn, VoiceReply,
)
from .runtime import generate_reply, synthesize_reply, transcribe_turn


class Conversation:
    """Own one session's system prompt and bounded, completed message pairs."""

    def __init__(self, session: Session, system: str, max_turns: int = 6) -> None:
        if max_turns < 1:
            raise ValueError("Context limit must be positive")
        self.session = session
        self.system = Message("system", system)
        self.max_turns = max_turns
        self._history: tuple[Message, ...] = ()
        self._lock = asyncio.Lock()

    @property
    def messages(self) -> tuple[Message, ...]:
        return (self.system, *self._history)

    def _prompt_messages(self, prompt: str) -> tuple[Message, ...]:
        if not prompt.strip():
            raise ValueError("User prompt must not be empty")
        # Reserve one turn for the new prompt, retaining only whole pairs.
        history = self._history[-2 * (self.max_turns - 1):] if self.max_turns > 1 else ()
        return (self.system, *history, Message("user", prompt))

    def _remember(self, messages: tuple[Message, ...], reply: str) -> None:
        self._history = (*messages[1:], Message("assistant", reply))

    async def reply(self, provider: LLMProvider, prompt: str, emit: Callable[[Event], None]) -> str:
        async with self._lock:
            messages = self._prompt_messages(prompt)
            result = await generate_reply(provider, messages, self.session.new_turn(), emit)
            self._remember(messages, result)
            return result

    async def voice_reply(
        self, audio: Audio, stt: STTProvider, llm: LLMProvider, tts: TTSProvider,
        emit: Callable[[Event], None], *, max_seconds: float = 180, sample_rate: int = 16000,
        turn: Turn | None = None,
        on_audio: Callable[[Audio], Awaitable[None]] | None = None,
        on_audio_done: Callable[[], Awaitable[None]] | None = None,
        sentence_max_chars: int = 200, chunk_queue_size: int = 3,
    ) -> VoiceReply:
        async with self._lock:
            turn = self.session.new_turn() if turn is None else turn
            if (turn.tenant_id, turn.session_id) != (self.session.tenant_id, self.session.session_id):
                raise ValueError("Turn does not belong to this conversation")
            started = perf_counter()
            emit(Event(turn, "turn.started"))
            try:
                if not 0 < audio.duration_seconds <= max_seconds:
                    raise ValueError("Audio duration is outside the permitted range")
                transcript = await transcribe_turn(stt, normalize(audio, sample_rate), turn, emit)
                if on_audio is not None:
                    emit(Event(turn, "stt.final", transcript=transcript,
                               audio_offset_ms=audio.duration_seconds * 1000))
                messages = self._prompt_messages(transcript.text)
                if on_audio is None:
                    reply = await generate_reply(llm, messages, turn, emit)
                    speech = await synthesize_reply(tts, reply, turn, emit)
                else:
                    from .live.streaming import stream_speech
                    reply, speech = await stream_speech(
                        llm, tts, messages, turn, emit, on_audio, max_seconds=max_seconds,
                        max_chars=sentence_max_chars, queue_size=chunk_queue_size,
                    )
                if not 0 < speech.duration_seconds <= max_seconds:
                    raise ValueError("Speech duration is outside the permitted range")
                if on_audio_done is not None:
                    await on_audio_done()
                self._remember(messages, reply)
            except asyncio.CancelledError:
                emit(Event(turn, "turn.cancelled", (perf_counter() - started) * 1000))
                raise
            except BaseException as error:
                emit(Event(turn, "turn.failed", (perf_counter() - started) * 1000,
                           type(error).__name__))
                raise
            emit(Event(turn, "turn.completed", (perf_counter() - started) * 1000))
            return VoiceReply(turn, transcript, reply, speech)
