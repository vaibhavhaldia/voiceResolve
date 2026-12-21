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
    timeout_seconds: int = 30
    local_only: bool = True
    allow_paid_providers: bool = False
    pstn_enabled: bool = False
    whatsapp_enabled: bool = False
    monthly_external_budget_usd: Decimal = Decimal("0")
    max_call_seconds: int = 180
    max_concurrent_sessions: int = 2
    max_context_turns: int = 6
    max_tool_rounds: int = 3
    eval_daily_case_limit: int = 20

    def __post_init__(self) -> None:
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
            raise ValueError("Only configured local providers are supported at this step")

        url = urlsplit(self.llm_base_url)
        if (
            url.scheme != "http"
            or url.hostname not in {"127.0.0.1", "::1", "localhost"}
            or url.username is not None
            or url.password is not None
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ValueError("Ollama URL must be a local HTTP origin")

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
        if min(
            self.timeout_seconds,
            self.max_call_seconds,
            self.max_concurrent_sessions,
            self.max_context_turns,
            self.max_tool_rounds,
            self.eval_daily_case_limit,
        ) <= 0:
            raise ValueError("Runtime limits must be positive")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        defaults = cls()
        values = {}
        for name in defaults.__dataclass_fields__:
            default = getattr(defaults, name)
            key = name.upper()
            if name.startswith(("stt_", "llm_", "tts_")) or name in {"language", "timeout_seconds"}:
                key = f"VOICE_{key}"
            if key not in env:
                continue
            raw = env[key]
            try:
                if isinstance(default, bool):
                    values[name] = read_bool(raw)
                elif isinstance(default, int):
                    values[name] = int(raw)
                elif isinstance(default, Decimal):
                    values[name] = Decimal(raw)
                else:
                    values[name] = raw
            except (ValueError, InvalidOperation):
                raise ValueError(f"Invalid configuration value for {key}") from None
        return cls(**values)
