import pytest

from voiceresolve.config import Settings


def test_zero_cost_defaults():
    settings = Settings.from_env({})
    assert settings.local_only
    assert not settings.allow_paid_providers
    assert not settings.pstn_enabled
    assert not settings.whatsapp_enabled
    assert settings.monthly_external_budget_usd == 0
    assert settings.stt_device == "cpu"
    assert settings.stt_sample_rate == 16000
    assert (settings.max_call_seconds, settings.max_concurrent_sessions) == (180, 2)
    assert (settings.max_tool_rounds, settings.eval_daily_case_limit) == (3, 20)


def test_local_overrides():
    settings = Settings.from_env({
        "VOICE_STT_MODEL": "base",
        "VOICE_LLM_MODEL": "qwen2.5:3b",
        "VOICE_LANGUAGE": "hi",
        "VOICE_TIMEOUT_SECONDS": "60",
    })
    assert (settings.stt_model, settings.language, settings.timeout_seconds) == ("base", "hi", 60)


@pytest.mark.parametrize("key,value", [
    ("LOCAL_ONLY", "false"),
    ("ALLOW_PAID_PROVIDERS", "true"),
    ("PSTN_ENABLED", "true"),
    ("WHATSAPP_ENABLED", "true"),
    ("MONTHLY_EXTERNAL_BUDGET_USD", "1"),
    ("VOICE_LLM_BASE_URL", "https://example.com"),
    ("VOICE_LLM_BASE_URL", "http://localhost@example.com"),
    ("VOICE_LLM_PROVIDER", "hosted"),
    ("VOICE_STT_DEVICE", "mps"),
    ("VOICE_STT_SAMPLE_RATE", "8000"),
    ("VOICE_TIMEOUT_SECONDS", "0"),
    ("LOCAL_ONLY", "maybe"),
    ("MAX_CALL_SECONDS", "invalid"),
    ("MONTHLY_EXTERNAL_BUDGET_USD", "abc"),
])
def test_reject_invalid_or_external_settings(key, value):
    with pytest.raises(ValueError):
        Settings.from_env({key: value})
