"""One room-scoped voice worker with batch and streamed response paths."""

import asyncio
from collections.abc import Awaitable, Callable

from ..config import Settings
from ..context import Conversation
from ..contracts import Audio, Event, LLMProvider, STTProvider, TTSProvider, Turn, VoiceReply
from ..prompts import SYSTEM_PROMPT
from .rooms import RoomScope


class VoiceWorker:
    def __init__(
        self, settings: Settings, scope: RoomScope,
        stt: STTProvider, llm: LLMProvider, tts: TTSProvider,
        emit: Callable[[Event], None], system: str = SYSTEM_PROMPT,
    ) -> None:
        settings.validate_local_policy()
        self.settings = settings
        self.conversation = Conversation(scope.session, system, settings.max_context_turns)
        self.stt = stt
        self.llm = llm
        self.tts = tts
        self.emit = emit

    async def handle(self, audio: Audio, *, turn: Turn | None = None,
                     on_audio: Callable[[Audio], Awaitable[None]] | None = None,
                     on_audio_done: Callable[[], Awaitable[None]] | None = None) -> VoiceReply:
        async with asyncio.timeout(self.settings.timeout_seconds * 3):
            return await self.conversation.voice_reply(
                audio, self.stt, self.llm, self.tts, self.emit,
                max_seconds=self.settings.max_call_seconds, sample_rate=self.settings.stt_sample_rate,
                turn=turn, on_audio=on_audio, on_audio_done=on_audio_done,
                sentence_max_chars=self.settings.llm_sentence_max_chars,
                chunk_queue_size=self.settings.tts_chunk_queue_size,
            )
