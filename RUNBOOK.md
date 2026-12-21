# Runbook

## Step 01 smoke check

Activate the existing .venv, then run:

```sh
PYTHONPATH=src python -m voiceresolve
python -m pytest -q
```

If configuration fails, inspect .env.example. Use CPU/INT8 and a loopback Ollama origin. Source a local .env explicitly as documented in README.md. Keep external feature flags disabled.

## Deferred local integration checks

Ollama model availability will be checked in Step 05. Microphone permission and device selection will be checked in Step 03. Platform voice installation, Hindi and Hinglish pronunciation will be checked in Step 06. Use synthetic or consented audio and avoid logging raw customer speech.

## Steps 02–04

- Run the commands in README.md and allow Terminal microphone access if macOS prompts.
- WAV input must be uncompressed 16-bit PCM. Inspect it before normalization.
- If model load fails, verify the cached model directory and tokenizer.json. Inference runs with local files only.
- Set VOICE_LANGUAGE=en or hi for language hints; auto is the default and can identify dominant language in Hinglish.
- STT completed events report milliseconds including model initialization on the first request. Divide seconds by clip duration for RTF.
- Inspect events for correlation IDs. Test fixtures are synthetic; do not include private speech in shared logs.
