"""In-memory, session-scoped conversation history."""

import asyncio

from .contracts import Event, LLMProvider, Message, Session
from .runtime import generate_reply
from collections.abc import Callable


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

    async def reply(self, provider: LLMProvider, prompt: str, emit: Callable[[Event], None]) -> str:
        if not prompt.strip():
            raise ValueError("User prompt must not be empty")
        async with self._lock:
            user = Message("user", prompt)
            # Reserve one turn for the new prompt, retaining only whole pairs.
            history = self._history[-2 * (self.max_turns - 1):] if self.max_turns > 1 else ()
            result = await generate_reply(provider, (self.system, *history, user),
                                          self.session.new_turn(), emit)
            self._history = (*history, user, Message("assistant", result))
            return result
