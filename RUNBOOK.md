# Runbook

## Step 01 smoke check

Activate the existing .venv, then run:

```sh
PYTHONPATH=src python -m voiceresolve
python -m pytest -q
```

If configuration fails, inspect .env.example. Use CPU/INT8 and a loopback Ollama origin. Source a local .env explicitly as documented in README.md. Keep external feature flags disabled.

## Deferred local integration checks

Ollama model availability was verified in Step 05. Microphone permission and device selection require developer checks. Platform voices Rishi and Lekha were found locally and WAV synthesis verified in Step 06; developer pronunciation review remains pending. Use synthetic or consented audio and avoid logging raw customer speech.

## Steps 02–04

- Run the commands in README.md and allow Terminal microphone access if macOS prompts.
- WAV input must be uncompressed 16-bit PCM. Inspect it before normalization.
- If model load fails, verify the cached model directory and tokenizer.json. Inference runs with local files only.
- Set VOICE_LANGUAGE=en or hi for language hints; auto is the default and can identify dominant language in Hinglish.
- STT completed events report milliseconds including model initialization on the first request. Divide seconds by clip duration for RTF.
- Inspect events for correlation IDs. Test fixtures are synthetic; do not include private speech in shared logs.

## Step 05

- Use `ollama list` to verify an installed local chat model. Start the local Ollama server with cloud features disabled if it is not already running.
- Use `python -m voiceresolve generate 'your test prompt'` with `PYTHONPATH=src`. `--repeat 2` repeats the same stateless request and emits independent timings under one session.
- Connection or HTTP failures produce `llm.failed` events and a nonzero CLI exit. The model is never automatically pulled by VoiceResolve. To test alternate models, explicitly install a local chat model first.

## Steps 06–07

- Use `say -v '?'` to list installed voices. Override VOICE_TTS_VOICE and VOICE_TTS_HINDI_VOICE with installed voice names.
- Synthesis produces PCM16 WAV and tts.completed or tts.failed events.
- The chat command creates a fresh conversation per invocation. MAX_CONTEXT_TURNS controls the number of turns retained; default six.
