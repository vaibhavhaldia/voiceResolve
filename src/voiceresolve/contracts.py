"""Transport-independent data and provider contracts for voice turns."""

from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import uuid4


@dataclass(frozen=True)
class Session:
    tenant_id: str = "local-development"
    session_id: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self) -> None:
        if not self.tenant_id.strip() or not self.session_id.strip():
            raise ValueError("Tenant and session identifiers must be nonempty")

    def new_turn(self) -> "Turn":
        return Turn(self.tenant_id, self.session_id)


@dataclass(frozen=True)
class Turn:
    tenant_id: str
    session_id: str
    turn_id: str = field(default_factory=lambda: str(uuid4()))
    trace_id: str = field(default_factory=lambda: str(uuid4()))


@dataclass(frozen=True)
class Audio:
    pcm: bytes
    sample_rate: int
    channels: int = 1
    encoding: Literal["pcm_s16le"] = "pcm_s16le"

    def __post_init__(self) -> None:
        if self.sample_rate <= 0 or self.channels <= 0:
            raise ValueError("Invalid audio format")
        if self.encoding != "pcm_s16le":
            raise ValueError("Unsupported audio encoding")
        if len(self.pcm) % (2 * self.channels):
            raise ValueError("Incomplete PCM frame")

    @property
    def duration_seconds(self) -> float:
        return len(self.pcm) / (2 * self.channels * self.sample_rate)


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    language_probability: float | None = None


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class Event:
    turn: Turn
    name: Literal[
        "stt.started", "stt.completed", "stt.failed",
        "llm.started", "llm.completed", "llm.failed",
        "tts.started", "tts.completed", "tts.failed",
    ]
    elapsed_ms: float | None = None
    error_type: str | None = None
    schema_version: int = 1


class STTProvider(Protocol):
    async def transcribe(self, audio: Audio, turn: Turn) -> Transcript: ...


class LLMProvider(Protocol):
    async def generate(self, messages: tuple[Message, ...], turn: Turn) -> str: ...


class TTSProvider(Protocol):
    async def synthesize(self, text: str, turn: Turn) -> Audio: ...
