# VoiceResolve V2

Local-first multilingual voice intelligence engine and future multi-tenant customer support platform. The 23-page VoiceResolve_V2_Project_Blueprint.pdf is the authoritative project specification.

## Phase 1 — Local voice foundation

Steps 01–07 are implemented, including local audio I/O, transcription and local Ollama generation. Developer hardware and quality checks are pending. Python 3.12 is the tested baseline. The configuration smoke check uses only the standard library.

### Setup

From the project directory:

```sh
python3.12 -m venv .venv  # only if the environment does not already exist
source .venv/bin/activate
python -m pip install -e '.[dev]' # if dependencies are missing
cp -n .env.example .env
set -a
source .env
set +a
PYTHONPATH=src python -m voiceresolve
python -m pytest -q
```

Expected output includes local-only configuration validated, STT CPU/INT8, Ollama and platform TTS. Audio, transcription and text generation commands are available; local speech synthesis and multi-turn text chat are available; full spoken reply orchestration follows in Step 08.

See ARCHITECTURE.md for design, PROGRESS.md for gates, CONTEXT.md for handoff, MEASUREMENTS.md for evidence, LATENCY_BUDGET.md for targets and RUNBOOK.md for troubleshooting.

### Steps 02–04 development commands

Run with the virtual environment active:

```sh
export PYTHONPATH=src
python -m voiceresolve record english.wav --seconds 5
python -m voiceresolve inspect english.wav
python -m voiceresolve play english.wav
python -m voiceresolve normalize english.wav english-16k.wav
python -m voiceresolve transcribe english-16k.wav
python -m pytest -q
```

Speak "I want to check my refund status" during capture. Repeat with Hindi and Hinglish. The transcript JSON is printed to stdout and correlated STT events to stderr. The current batch implementation accepts uncompressed 16-bit PCM WAV, normalizes to 16 kHz mono, and uses the cached multilingual Whisper model. For a missing model, explicitly acquire the licensed model before running inference. Model weights and tokenizer must be available locally.

### Steps 02–05 developer acceptance

Run from the project directory with the virtual environment active and `export PYTHONPATH=src`. Each case lists observable evidence for acceptance.

| Case | Command | Expected behavior |
|---|---|---|
| 02A | `python -m pytest -v tests/test_audio_stt.py -k 'sessions_and_turns or fake_stt_events or failed_stt_event'` | Three pass; unique turns/traces, fake provider replacement, correlated success/failure events |
| 03A | `python -m voiceresolve record /tmp/vr-english.wav --seconds 5` | Five-second recording of your voice |
| 03B | `python -m voiceresolve inspect /tmp/vr-english.wav` | 16,000 Hz, one channel, PCM16 little-endian, five seconds |
| 03C | `python -m voiceresolve play /tmp/vr-english.wav` | Intelligible recording played through speakers |
| 03D | `python -m pytest -v tests/test_audio_stt.py -k 'normalization or invalid_wav or unsupported_sample_width'` | Three pass, including 48 kHz stereo to 16 kHz mono and malformed WAV rejection |
| 04A | `python -m voiceresolve transcribe /tmp/vr-english.wav --repeat 2` | Two transcripts with same session ID, distinct turn/trace IDs and two elapsed times; second run reuses the loaded model |
| 05A | `ollama list` | `qwen2.5:3b` installed |
| 05B | `python -m voiceresolve generate 'I want to check my refund status.' --repeat 2` | Two relevant replies, no fabricated refund status, correlated LLM timing events |
| 05C | `VOICE_LLM_MODEL=missing-model:latest python -m voiceresolve generate 'test'` | Nonzero exit, local model rejected, no automatic download |
| 05D | `VOICE_LLM_BASE_URL=http://127.0.0.1:1 python -m voiceresolve generate 'test'` | Nonzero exit, connection error, `llm.failed` event |
| 05E | `VOICE_LLM_PROVIDER=hosted python -m voiceresolve generate 'test'` | Configuration rejected before inference |
| Regression | `python -m pytest -v` | All tests pass |

For multilingual STT record separate five-second samples, saying each phrase exactly once. Use the same transcribe command as 04A for each file.

| File | Phrase |
|---|---|
| `/tmp/vr-english.wav` | I want to check my refund status. |
| `/tmp/vr-hindi.wav` | मुझे अपने ऑर्डर की जानकारी चाहिए। |
| `/tmp/vr-hinglish.wav` | मेरा payment successful हुआ लेकिन order confirm नहीं हुआ। |

Compare the output with your actual words, noting omissions and substitutions. Repeat with silence and background noise, and record any hallucinated text. For latency, use `elapsed_ms / 1000 / audio_duration_seconds` to calculate RTF. The first STT run includes model initialization. The second reuses the same model. Compare `VOICE_STT_MODEL=base` against `small` on the same WAV after explicitly acquiring the base model. Verify offline transcription with the already cached model while Wi-Fi is off.

For Ollama, use an installed alternate chat model to compare the same English, Hindi and Hinglish prompts with `VOICE_LLM_MODEL=<installed-model>`. Record elapsed time, relevance, language, and fabricated facts. Only `qwen2.5:3b` is the current verified chat model. Ollama cloud features should be disabled for offline checks (`OLLAMA_NO_CLOUD=1` when starting the server, or `disable_ollama_cloud` in Ollama server configuration). For quality review inspect `git diff`, the new `providers/ollama.py`, and `tests/test_llm.py`. The fake transport tests check the actual request schema and failure handling without contacting a model server.

### Steps 06–07 developer acceptance

With the virtual environment active and `export PYTHONPATH=src`:

```sh
python -m pytest -v tests/test_tts_context.py
python -m pytest -q
say -v '?' | grep -E 'Rishi|Lekha'
python -m voiceresolve synthesize 'I can help you check your refund status.' /tmp/vr-tts-en.wav
python -m voiceresolve synthesize 'कृपया अपना ऑर्डर नंबर बताइए।' /tmp/vr-tts-hi.wav
python -m voiceresolve synthesize 'आपका payment successful है। कृपया order ID बताइए।' /tmp/vr-tts-mixed.wav
for wav in /tmp/vr-tts-{en,hi,mixed}.wav; do
  python -m voiceresolve inspect "$wav"
  python -m voiceresolve play "$wav"
done
VOICE_TTS_VOICE=UnavailableVoice python -m voiceresolve synthesize 'Hello' /tmp/vr-tts-fail.wav
VOICE_TTS_PROVIDER=hosted python -m voiceresolve synthesize 'Hello' /tmp/vr-tts-hosted.wav
```

Expect 16 kHz mono PCM16 output, positive duration, and correlated TTS timings. Listen to all three samples for intelligibility, pronunciation and mixed-language quality. In auto mode Devanagari text selects Lekha; other text selects Rishi. Set `VOICE_LANGUAGE=hi` to try romanized Hindi with Lekha. Voices must be installed locally. The unavailable voice and hosted provider cases must fail.

```sh
python -m voiceresolve chat 'My order reference is VR-4812.' 'What is my order reference?'
python -m voiceresolve chat 'What is my order reference?'
MAX_CONTEXT_TURNS=1 python -m voiceresolve chat 'My order reference is VR-4812.' 'What is my order reference?'
```

The first chat should recall VR-4812; the second starts a fresh session and should ask for the reference. With one context turn, only the current prompt is sent along with the system instruction. Memory is in-process and holds up to six complete user/assistant pairs by default, with the current turn included in that limit. Automated tests verify exact eviction, tenant/session isolation, failed-turn preservation and concurrent turn serialization regardless of model behavior.
