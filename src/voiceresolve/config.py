"""Validated configuration for the local development profile."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit


def read_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise ValueError("Boolean settings must be true or false")
    return normalized == "true"


@dataclass(frozen=True)
class Settings:
    stt_provider: str = "whisper"
    stt_model: str = "small"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"
    llm_provider: str = "ollama"
    llm_model: str = "qwen2.5:3b"
    llm_base_url: str = "http://127.0.0.1:11434"
    tts_provider: str = "platform"
    tts_voice: str = "Rishi"
    tts_hindi_voice: str = "Lekha"
    language: str = "auto"
    stt_sample_rate: int = 16000
    stt_partial_interval_ms: int = 1000
    llm_sentence_max_chars: int = 200
    tts_chunk_queue_size: int = 3
    timeout_seconds: int = 30
    media_buffer_frames: int = 50
    live_idle_timeout_seconds: int = 30
    live_speech_timeout_seconds: int = 10
    live_response_timeout_seconds: int = 60
    live_max_utterances: int = 8
    live_filler_delay_ms: int = 2000
    vad_threshold: float = 0.5
    vad_min_speech_ms: int = 128
    vad_silence_ms: int = 500
    vad_pre_roll_ms: int = 160
    vad_max_utterance_seconds: int = 30
    local_only: bool = True
    allow_paid_providers: bool = False
    pstn_enabled: bool = False
    whatsapp_enabled: bool = False
    monthly_external_budget_usd: Decimal = Decimal("0")
    max_call_seconds: int = 180
    max_concurrent_sessions: int = 2
    live_drain_seconds: int = 15
    max_context_turns: int = 6
    max_tool_rounds: int = 3
    business_context_bytes: int = 4096
    business_max_turns: int = 8
    business_max_tool_attempts: int = 6
    business_max_recovery_attempts: int = 2
    eval_daily_case_limit: int = 20

    def validate_local_policy(self) -> None:
        if (
            not self.local_only
            or self.allow_paid_providers
            or self.pstn_enabled
            or self.whatsapp_enabled
            or self.monthly_external_budget_usd != 0
        ):
            raise ValueError("External operations are disabled in the current local profile")

        if (self.stt_provider, self.llm_provider, self.tts_provider) != (
            "whisper", "ollama", "platform"
        ):
            raise ValueError("Only configured local providers are supported")

        url = urlsplit(self.llm_base_url)
        if (
            url.scheme != "http"
            or url.hostname not in {"127.0.0.1", "::1", "localhost"}
            or url.username is not None
            or url.password is not None
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
            or url.port == 0
        ):
            raise ValueError("Ollama URL must be a local HTTP origin")

    @property
    def local_llm_origin(self) -> str:
        self.validate_local_policy()
        url = urlsplit(self.llm_base_url)
        if url.hostname == "localhost":
            port = f":{url.port}" if url.port is not None else ""
            return f"http://127.0.0.1{port}"
        return self.llm_base_url

    def __post_init__(self) -> None:
        self.validate_local_policy()
        if self.stt_device != "cpu" or self.stt_compute_type != "int8":
            raise ValueError("Current STT baseline requires CPU and INT8")
        if self.language not in {"auto", "en", "hi"}:
            raise ValueError("Language must be auto, en or hi")
        if self.stt_sample_rate != 16000:
            raise ValueError("STT sample rate must be 16000 Hz")
        if not all(value.strip() for value in (
            self.stt_model, self.llm_model, self.tts_voice, self.tts_hindi_voice
        )):
            raise ValueError("Model and voice settings must not be empty")
        if not 250 <= self.stt_partial_interval_ms <= 10000:
            raise ValueError("Partial STT interval must be between 250 and 10000 ms")
        if not 40 <= self.llm_sentence_max_chars <= 1000:
            raise ValueError("Sentence size must be between 40 and 1000 characters")
        if not 1 <= self.tts_chunk_queue_size <= 10:
            raise ValueError("TTS chunk queue size must be between 1 and 10")
        if not 0 <= self.live_filler_delay_ms <= 60000:
            raise ValueError("Filler delay must be between 0 and 60000 ms")
        if not 0 <= self.live_drain_seconds <= 180:
            raise ValueError("Drain grace must be between 0 and 180 seconds")
        if not 1 <= self.live_max_utterances <= 100:
            raise ValueError("Live utterance limit must be between 1 and 100")
        if min(self.live_idle_timeout_seconds, self.live_speech_timeout_seconds,
               self.live_response_timeout_seconds) <= 0:
            raise ValueError("Live timeouts must be positive")
        if not 1 <= self.media_buffer_frames <= 500:
            raise ValueError("Media buffer capacity must be between 1 and 500 frames")
        if not 0 < self.vad_threshold < 1:
            raise ValueError("VAD threshold must be between zero and one")
        if not 32 <= self.vad_min_speech_ms <= 1000:
            raise ValueError("VAD minimum speech must be between 32 and 1000 ms")
        if not 32 <= self.vad_silence_ms <= 5000:
            raise ValueError("VAD silence must be between 32 and 5000 ms")
        if not 0 <= self.vad_pre_roll_ms <= 1000:
            raise ValueError("VAD pre-roll must be between zero and 1000 ms")
        if not 1 <= self.vad_max_utterance_seconds <= 180:
            raise ValueError("VAD maximum utterance duration must be between 1 and 180 seconds")
        if min(
            self.timeout_seconds,
            self.max_call_seconds,
            self.max_concurrent_sessions,
            self.max_context_turns,
            self.max_tool_rounds,
            self.business_context_bytes,
            self.business_max_turns,
            self.business_max_tool_attempts,
            self.business_max_recovery_attempts,
        ) <= 0:
            raise ValueError("Runtime limits must be positive")
        if self.eval_daily_case_limit < 0:
            raise ValueError("Daily evaluation case limit must be nonnegative")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        defaults = cls()
        values = {}
        for name in defaults.__dataclass_fields__:
            default = getattr(defaults, name)
            key = name.upper()
            if name.startswith(("stt_", "llm_", "tts_", "media_", "vad_", "live_")) or name in {"language", "timeout_seconds"}:
                key = f"VOICE_{key}"
            if key not in env:
                continue
            raw = env[key]
            try:
                if isinstance(default, bool):
                    values[name] = read_bool(raw)
                elif isinstance(default, int):
                    values[name] = int(raw)
                elif isinstance(default, float):
                    values[name] = float(raw)
                elif isinstance(default, Decimal):
                    values[name] = Decimal(raw)
                else:
                    values[name] = raw
            except (ValueError, InvalidOperation):
                raise ValueError(f"Invalid configuration value for {key}") from None
        return cls(**values)
