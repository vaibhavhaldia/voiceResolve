# VoiceResolve V2

Local-first multilingual voice intelligence engine and future multi-tenant customer support platform. The 23-page VoiceResolve_V2_Project_Blueprint.pdf is the authoritative project specification.

## Phase 1 — Local voice foundation

Steps 01–04 are implemented, including local audio I/O and transcription. Developer hardware and quality checks are pending. Python 3.12 is the tested baseline. The configuration smoke check uses only the standard library.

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

Expected output includes local-only configuration validated, STT CPU/INT8, Ollama and platform TTS. The audio and transcription commands below are available; reply generation follows in Steps 05–08.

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
