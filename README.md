# VoiceResolve V2

Local-first multilingual voice intelligence engine and future multi-tenant customer support platform. The 23-page VoiceResolve_V2_Project_Blueprint.pdf is the authoritative project specification.

## Phase 1 — Local voice foundation

Steps 01–09 are implemented, including local audio I/O, transcription, Ollama generation, macOS TTS and the complete batch voice pipeline. Developer microphone, listening, quality and offline checks are pending. Python 3.12 is the tested baseline. The configuration smoke check uses only the standard library.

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

Expected output includes local-only configuration validated, STT CPU/INT8, Ollama and platform TTS. Audio, transcription and text generation commands are available; local speech synthesis, multi-turn text chat and voice conversations are available.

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

### Steps 08–09 developer acceptance

Activate the environment and set `PYTHONPATH=src`. Start Ollama locally with its cloud features disabled and the selected model already installed.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -v
python -m pytest -v tests/test_voice_pipeline.py
```

Expected 59 total tests and 13 pipeline/policy tests.

Create a reproducible WAV and run the voice pipeline:

```sh
python -m voiceresolve synthesize 'I want to check my refund status.' /tmp/vr08-en.wav
python -m voiceresolve voice /tmp/vr08-en.wav --output-dir /tmp/vr08-replies --play
```

The command prints transcript, reply, output WAV path and identifiers. Inspect the generated file using `python -m voiceresolve inspect <reply-wav>`. The response should request an order or transaction reference. Events on stderr include STT, LLM, TTS, complete batch turn and playback timings. Stage and turn events share a trace ID. Turn completion measures normalization through synthesized audio, excluding input acquisition, file output and playback. Playback duration is measured separately; first audible audio and streaming latency remain unmeasured.

Run a multilingual session with synthetic speech:

```sh
python -m voiceresolve synthesize 'मुझे अपने ऑर्डर की जानकारी चाहिए।' /tmp/vr08-hi.wav
python -m voiceresolve synthesize 'मेरा payment successful हुआ लेकिन order confirm नहीं हुआ।' /tmp/vr08-mixed.wav
python -m voiceresolve voice /tmp/vr08-en.wav /tmp/vr08-hi.wav /tmp/vr08-mixed.wav --output-dir /tmp/vr08-multilingual --play
```

Review transcripts and replies for accuracy and intelligibility, especially Hindi and mixed-language text. The observed synthetic samples completed but contained accuracy and response-quality issues.

Microphone and multi-turn recall:

```sh
python -m voiceresolve voice --mic --seconds 5 --turns 2 --output-dir /tmp/vr08-mic --play
```

Speak your order reference in the first turn, then ask for it in the second. Inspect the transcript before judging recall. Each turn has a unique trace ID and both share one session ID. macOS may request microphone permission.

Record local JSON logs and verify failure behavior:

```sh
python -m voiceresolve voice /tmp/vr08-en.wav --output-dir /tmp/vr08-replies 2> /tmp/vr08-events.jsonl
VOICE_LLM_BASE_URL=http://127.0.0.1:1 python -m voiceresolve voice /tmp/vr08-en.wav --output-dir /tmp/vr08-failed
```

The second command should emit `llm.failed` and `turn.failed`, exit nonzero, and produce no new reply WAV. Logs contain event metadata; the stdout transcript and reply can contain user speech.

Local-only rejection checks:

```sh
VOICE_STT_PROVIDER=hosted python -m voiceresolve
VOICE_LLM_PROVIDER=hosted python -m voiceresolve
VOICE_TTS_PROVIDER=hosted python -m voiceresolve
VOICE_LLM_BASE_URL=http://example.com:11434 python -m voiceresolve
LOCAL_ONLY=false python -m voiceresolve
ALLOW_PAID_PROVIDERS=true python -m voiceresolve
```

All six must fail before provider initialization.

With cached Whisper weights and tokenizer, installed macOS voices and an already installed local Ollama model, disable Wi-Fi and repeat the WAV test without API credentials:

```sh
env -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u HF_TOKEN -u HUGGING_FACE_HUB_TOKEN -u OLLAMA_API_KEY   python -m voiceresolve voice /tmp/vr08-en.wav --output-dir /tmp/vr08-offline --play
```

Expected a valid spoken reply. The local client restricts HTTP to numeric loopback, disables redirects and environment proxies and checks model installation. Whisper loads local files only. Keep Ollama cloud features disabled; application checks do not impose an OS-wide network firewall.

Phase 1 interview questions: [PDF](output/pdf/VoiceResolve_Phase_1_Interview_Questions.pdf).


## Phase 2 — Real-time voice engine

Steps 10–11 add local LiveKit rooms, short-lived scoped participant access tokens, a room voice worker and a WAV probe client. The probe publishes a complete utterance as WebRTC audio. The worker passes it to the existing batch conversation pipeline and publishes the synthesized response on a new audio track. Steps 12–13 add fixed media framing, bounded receive buffers and automatic speech endpointing. Steps 14–15 add incremental prefix transcription, streaming Ollama responses and sentence-level speech synthesis. Steps 16–17 add barge-in on a new speech track, stale audio cancellation, truthful delay fillers and session limits. Step 18 provides the browser client with a persistent microphone track and multiple completed responses in one room.

### Steps 10–11 developer acceptance

Install the optional Python SDKs (already installed during implementation in the project virtual environment). Install the LiveKit server on macOS using Homebrew if it is not present.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pip install -e '.[dev,live]'
python -m pytest -q
python -m pytest -v tests/test_live.py
brew install livekit
```

Expect the full suite to pass (138 tests after Step 18) and 17 live-component tests. The offline CLI continues to use the base dependencies.

In terminal 1, from the project directory:

```sh
livekit-server --dev --config config/livekit.local.yaml
```

The checked-in server configuration is for a single Mac and advertises numeric loopback. Development credentials are the default devkey/secret supplied by LiveKit dev mode. Use locally only.

In terminal 2, from the project directory:

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880
export LIVEKIT_API_KEY=devkey
export LIVEKIT_API_SECRET=secret
python -m voiceresolve live-room --session demo
python -m voiceresolve live-participants --session demo
python -m voiceresolve live-token --session demo --role user --ttl 120
```

Expect room vr-17-local-development-demo, a limit of two participants, an initially empty participant list and a signed JWT valid for 120 seconds. The token is a bearer credential; keep it local. Room names contain tenant and session identifiers; use opaque IDs. Both the user and worker have room-join, audio publication and subscription grants. The worker can also publish a reliable reply-completion message as of Step 15. User data publishing, room creation, listing, recording and moderation are denied by the join grants. The developer room-management CLI uses the local server key and secret directly.

With Ollama running and qwen2.5:3b installed, start the worker in terminal 2:

```sh
python -m voiceresolve live-worker --session demo
```

Wait for the JSON ready message. The worker waits for a user audio track, detects the first speech endpoint, generates and publishes the reply, and exits. Its total room lifetime is bounded by MAX_CALL_SECONDS (default 180).

In terminal 3, from the project directory:

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880
export LIVEKIT_API_KEY=devkey
export LIVEKIT_API_SECRET=secret
python -m voiceresolve live-participants --session demo
python -m voiceresolve synthesize 'I want to check my refund status.' /tmp/vr10-input.wav
python -m voiceresolve live-probe --session demo /tmp/vr10-input.wav /tmp/vr11-reply.wav --play
python -m voiceresolve inspect /tmp/vr11-reply.wav
```

The participant list should contain worker. The worker prints the transcript, reply and correlated STT/LLM/TTS events; the probe receives streamed sentence audio by WebRTC, saves and plays a 16 kHz mono PCM WAV. Both participants then disconnect. If the empty room has expired before the worker joins, recreate it with live-room. Restart the worker before each new probe.

Local-only and token-scope checks:

```sh
LIVEKIT_URL=wss://example.livekit.cloud:443 python -m voiceresolve live-room --session demo
python -m voiceresolve live-token --session demo --role user --ttl 601
```

Both must fail. Verify signed JWT grants, expiry, tenant/session naming, provider reuse, frame duration and participant filtering through tests/test_live.py. Use a fresh room scope for isolation checks. The worker handles one completed spoken reply per invocation and can accept replacement utterances during that reply. Continuous microphone sessions follow in Step 18.

Official setup and token reference: [Local LiveKit](https://docs.livekit.io/transport/self-hosting/local/) and [Access tokens and grants](https://docs.livekit.io/frontends/reference/tokens-grants/).

### Steps 12–13 developer acceptance

Activate the environment and run all tests. Silero VAD v6 uses the ONNX model bundled with the installed Faster-Whisper package and CPU ONNX Runtime. No model download or additional dependency installation is needed.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
python -m pytest -v tests/test_media_vad.py
```

Expect the full suite to pass (138 tests after Step 18) and 21 media/VAD tests. These cover framing and partial tails, 48 kHz stereo and other resampling, queue overflow failure, VAD state isolation, short noise bursts, short pauses, silence, end-of-track and maximum utterance length.

Create a local synthetic speech sample with half a second of leading silence and one second of trailing silence, plus a silence-only sample:

```sh
python -m voiceresolve synthesize 'I want to check my refund status.' /tmp/vr13-speech.wav
python - <<'PY'
from pathlib import Path
from voiceresolve.audio import read_wav, write_wav
from voiceresolve.contracts import Audio
speech = read_wav(Path('/tmp/vr13-speech.wav'))
write_wav(Path('/tmp/vr13-padded.wav'), Audio(bytes(16000) + speech.pcm + bytes(32000), 16000))
write_wav(Path('/tmp/vr13-silence.wav'), Audio(bytes(64000), 16000))
PY
afconvert -f WAVE -d LEI16@48000 -c 2 /tmp/vr13-padded.wav /tmp/vr13-48k.wav
python -m voiceresolve inspect /tmp/vr13-48k.wav
python -m voiceresolve vad /tmp/vr13-48k.wav --output /tmp/vr13-trimmed.wav
python -m voiceresolve inspect /tmp/vr13-trimmed.wav
python -m voiceresolve play /tmp/vr13-trimmed.wav
python -m voiceresolve vad /tmp/vr13-silence.wav
```

Expect 48 kHz stereo input; the detected utterance is 16 kHz mono, with a positive duration and reason silence. The default 500 ms endpoint delay is quantized to 32 ms model windows, so a measured 512 ms delay between detected speech end and endpoint is normal. The standalone silence command returns `{"speech_detected": false}`. If the input ends with confirmed speech before the silence threshold, the endpoint reason is track_end.

Test a longer silence threshold (with sufficiently long trailing quiet audio):

```sh
VOICE_VAD_SILENCE_MS=800 python -m voiceresolve vad /tmp/vr13-48k.wav
python -m pytest -v tests/test_media_vad.py -k 'overflow or reassembly or normalization'
```

The first endpoint should occur later; the tests verify that a full receive queue causes an explicit failure and that frame assembly preserves sample order.

For the real WebRTC test, start the local LiveKit server and set the development environment using the Steps 10–11 instructions. In the worker terminal:

```sh
python -m voiceresolve live-room --session vad-demo
python -m voiceresolve live-worker --session vad-demo
```

Wait for ready, then in the probe terminal:

```sh
python -m voiceresolve live-probe --session vad-demo /tmp/vr13-48k.wav /tmp/vr13-reply.wav --play
```

Check that the worker emits vad.speech_started, vad.speech_ended and vad.endpoint before STT begins. Each event carries the same turn/session/trace identity as subsequent provider events. The reply is published over WebRTC. Audio offsets and endpoint delay are measured against the received audio, excluding network wall time.

To verify the silence path, create a fresh room and worker in one terminal:

```sh
python -m voiceresolve live-room --session silence-demo
python -m voiceresolve live-worker --session silence-demo
```

Run the probe in the other terminal:

```sh
python -m voiceresolve live-probe --session silence-demo /tmp/vr13-silence.wav /tmp/vr13-silence-reply.wav
```

Expect vad.no_speech on the worker and nonzero client/worker exits without a reply WAV or any STT/LLM/TTS events.

Media defaults and VAD tuning can be changed via the environment:

| Setting | Default | Meaning |
|---|---:|---|
| VOICE_MEDIA_BUFFER_FRAMES | 50 | Application receive queue of 20 ms frames (1 s) |
| VOICE_VAD_THRESHOLD | 0.5 | Silero speech probability threshold |
| VOICE_VAD_MIN_SPEECH_MS | 128 | Minimum consecutive speech evidence |
| VOICE_VAD_SILENCE_MS | 500 | Quiet audio required to finalize a turn |
| VOICE_VAD_PRE_ROLL_MS | 160 | Leading audio retained around speech onset |
| VOICE_VAD_MAX_UTTERANCE_SECONDS | 30 | Upper bound on retained utterance audio |

The native SDK receive queue is separately bounded; its packet-loss and internal-overflow behavior is SDK-managed. Application queue overflow raises MediaOverflowError, and the worker emits media.failed. The probe appends quiet audio for endpointing. This WAV-based transport accepts a new utterance track during an active response as of Step 16. Continuous microphone capture follows in Step 18.

### Steps 14–15 developer acceptance

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
python -m pytest -v tests/test_streaming.py
```

Expect the full suite to pass (138 tests after Step 18) and 21 streaming tests. They exercise NDJSON completion/error handling, bounded partial decoding, multilingual sentence splitting, overlapping synthesis and generation, failed-turn history, trusted completion signaling and the offline streaming entry point.

Create a longer synthetic input to exercise tentative transcripts during capture:

```sh
python -m voiceresolve synthesize 'Hello, I would like to check my refund status because I placed an order last week and I have been waiting for an update from customer support.' /tmp/vr14-input.wav
```

Use the streaming LLM and sentence TTS path without the LiveKit server:

```sh
python -m voiceresolve voice /tmp/vr14-input.wav --stream --output-dir /tmp/vr15-offline --system 'Reply in exactly three short sentences. Acknowledge the customer, ask for the order reference and explain that customer records are unavailable.' --play
```

Expected a final transcript, LLM first-token and sentence events, TTS chunk events, and a combined reply WAV. The offline source is already recorded, so this command exercises final STT and streaming text/speech generation. The offline playback flag plays the completed reply.

For the live acceptance, start LiveKit in terminal 1:

```sh
livekit-server --dev --config config/livekit.local.yaml
```

In terminal 2, activate the environment and explicitly export the local development credentials:

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-room --session stream-demo
python -m voiceresolve live-worker --session stream-demo --system 'Reply in exactly three short sentences. Acknowledge the customer, ask for the order reference and explain that customer records are unavailable.'
```

With the worker ready, terminal 3 uses the same environment:

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-probe --session stream-demo /tmp/vr14-input.wav /tmp/vr15-reply.wav --play
python -m voiceresolve inspect /tmp/vr15-reply.wav
```

Check that the worker emits one or more stt.partial events, a vad.endpoint event, then one stt.final event with the complete utterance. Tentative text may change as speech accumulates; only final text is used as the user's LLM message. Events are correlated with the same turn and trace. Partial and final transcript events contain the actual text, so keep these local logs private.

Next check llm.first_token, llm.sentence, tts.chunk_started, tts.chunk_completed, tts.first_audio and playback.first_frame. Chunk indices are ordered. Generation, synthesis and WebRTC delivery run concurrently through bounded sentence and audio queues. The worker publishes one reply track and uses a room-scoped reliable data completion message; the probe saves only a completed streamed response, including possible inter-chunk and end-of-track silence. The probe's play flag plays the saved file. As of Steps 16–17, a second speech track can interrupt this response and queued stale audio is invalidated. Continuous microphone/browser playback follows in Step 18.

```sh
VOICE_STT_PARTIAL_INTERVAL_MS=2000 python -m voiceresolve live-worker --session stream-demo
```

This configures two-second prefix snapshots. Restart the worker and recreate the room before another probe if necessary. There is at most one partial inference in flight. Slower decoding can skip snapshots and a running final partial may delay the authoritative final pass.

| Setting | Default | Meaning |
|---|---:|---|
| VOICE_STT_PARTIAL_INTERVAL_MS | 1000 | Minimum audio-prefix growth between partial attempts |
| VOICE_LLM_SENTENCE_MAX_CHARS | 200 | Upper text chunk length, with sentence punctuation preferred |
| VOICE_TTS_CHUNK_QUEUE_SIZE | 3 | Capacity of each sentence and synthesized audio queue |

Faster-Whisper partials decode expanding retained audio prefixes at beam size 1; the authoritative final pass uses the existing beam size 5. This is chunked/repeated ASR rather than native streaming ASR. Ollama returns native incremental content deltas. macOS TTS synthesizes independent complete sentence chunks. The first-frame metric is time from endpoint detection to first PCM frame queued to the WebRTC source; it excludes network reception and actual speaker playback.

References: [Ollama streaming](https://docs.ollama.com/capabilities/streaming), [LiveKit audio source](https://docs.livekit.io/reference/python/livekit/rtc/audio_source.html).

### Steps 16–17 developer acceptance

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
python -m pytest -v tests/test_lifecycle.py
```

Expect the full suite to pass (138 Python tests after Step 18) and 16 lifecycle tests. Test coverage includes cancellation during playout, stale and in-flight frames, truthful filler ordering, Hindi filler selection, response-ready filler suppression, local worker slots, native Whisper cancellation admission, timeout and peer disconnect cleanup.

Prepare two user utterances:

```sh
python -m voiceresolve synthesize 'I want to check my refund status.' /tmp/vr16-first.wav
python -m voiceresolve synthesize 'Actually, I need help changing my delivery address.' /tmp/vr16-interrupt.wav
```

Start a local LiveKit server in terminal 1 if it is not running:

```sh
livekit-server --dev --config config/livekit.local.yaml
```

In worker terminal 2:

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-room --session barge-demo
VOICE_LIVE_FILLER_DELAY_MS=0 python -m voiceresolve live-worker --session barge-demo --system 'Answer refund questions in six clear sentences. For other questions answer in two short sentences. Never claim access to customer records.'
```

In probe terminal 3:

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-probe --session barge-demo /tmp/vr16-first.wav /tmp/vr16-reply.wav --interrupt /tmp/vr16-interrupt.wav --interrupt-after 0.25 --play
```

The probe waits for energy in the first response's received media, then sends the second WAV while it is playing. The worker confirms speech on the new track and invalidates the old response. The old turn reports barge_in.detected, playback.interrupted, turn.interrupted, turn.cancelled (if the turn had started), and playback.track_unpublished (if a reply track was open). The replacement has a new turn and trace ID in the same session, and only its completed audio is saved and played by the probe. The old turn's full assistant response is excluded from conversation history. The source estimates already-played audio from submitted samples minus queued duration; actual remote speaker delivery remains unmeasured. The barge-in event's elapsed_ms represents the audio-domain duration required to confirm speech; playback.interrupted measures queue invalidation and playback.track_unpublished measures local unpublish completion.

Test the natural filler. In the worker terminal:

```sh
python -m voiceresolve live-room --session filler-demo
VOICE_LIVE_FILLER_DELAY_MS=200 python -m voiceresolve live-worker --session filler-demo
```

In the probe terminal:

```sh
python -m voiceresolve live-probe --session filler-demo /tmp/vr16-first.wav /tmp/vr17-filler.wav --play
```

Expect a brief truthful filler ("One moment, please.") if the main response is slow, followed by the main response. An explicitly configured Hindi language or Hindi partial selects the Hindi filler; English is used when automatic language detection is unavailable. Fillers are separate from the generated assistant message. A filler that finishes after main audio becomes available is skipped. Delay zero disables fillers.

Test an idle room without publishing audio, in worker terminal 2:

```sh
python -m voiceresolve live-room --session idle-demo
VOICE_LIVE_IDLE_TIMEOUT_SECONDS=2 python -m voiceresolve live-worker --session idle-demo
```

Expect a nonzero exit, vad.no_speech and session.timeout with reason idle. No STT is invoked.

Test slow response cleanup in terminal 2:

```sh
python -m voiceresolve live-room --session timeout-demo
VOICE_LIVE_RESPONSE_TIMEOUT_SECONDS=1 VOICE_LIVE_FILLER_DELAY_MS=0 python -m voiceresolve live-worker --session timeout-demo
```

In terminal 3:

```sh
python -m voiceresolve live-probe --session timeout-demo /tmp/vr16-first.wav /tmp/vr17-timeout-reply.wav
```

Expect session.timeout with reason response and nonzero exits without a completed reply WAV. Native Whisper inference already in progress may take longer to drain; it cannot publish a stale transcript or speech. The same bounded response runtime cancels provider tasks on an interruption or an observed room/peer disconnect.

For a disconnect check, restart a fresh worker/probe and press Ctrl+C in the probe during playback. The CLI closes its room on SIGINT/SIGTERM; the worker should cancel and emit session.disconnected. Abrupt network loss or SIGKILL may be subject to the server's reconnect grace period, with response and session deadlines enforcing a bound.

| Setting | Default | Meaning |
|---|---:|---|
| VOICE_LIVE_FILLER_DELAY_MS | 2000 | Delay before one optional truthful filler; zero disables |
| VOICE_LIVE_IDLE_TIMEOUT_SECONDS | 30 | Wait for first utterance track |
| VOICE_LIVE_SPEECH_TIMEOUT_SECONDS | 10 | Wait for confirmed speech once track arrives |
| VOICE_LIVE_RESPONSE_TIMEOUT_SECONDS | 60 | Response deadline from endpoint through playout |
| VOICE_LIVE_MAX_UTTERANCES | 8 | Maximum attempted utterances, including replacements |
| MAX_CALL_SECONDS | 180 | Overall room lifetime deadline |
| MAX_CONCURRENT_SESSIONS | 2 | Local worker slots shared by processes using the same settings and temp directory |

The WAV probe uses a new track for each utterance and saves the final completed reply. It demonstrates actual overlapping WebRTC media, but plays the completed WAV locally. Step 18 adds the continuous browser media client; physical audible end-to-end interruption checks remain a developer acceptance task.

### Step 18 developer acceptance — Browser voice client

The local gateway serves the browser, creates a unique LiveKit room, starts one worker and issues a short-lived room-scoped user token. LiveKit's API key and secret stay in the Python gateway. The browser SDK is installed locally via npm; there is no runtime CDN dependency.

Install and run the tests from the project directory:

```sh
source .venv/bin/activate
export PYTHONPATH=src
npm ci --prefix web
python -m pytest -q
npm test --prefix web
```

Expected 138 Python tests and 3 browser-state JavaScript tests. The browser gateway uses the existing `live` Python extra; install `python -m pip install -e '.[dev,live]'` if the LiveKit Python SDKs are missing.

Terminal 1, start the local LiveKit server if it is not already running:

```sh
livekit-server --dev --config config/livekit.local.yaml
```

Terminal 2, start the local browser gateway (Ollama must be running):

```sh
source .venv/bin/activate
export PYTHONPATH=src
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-web --port 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765) in a browser on the same Mac.

1. Click **Start call** and grant microphone access. Wait for **Listening**.
2. Say "I want to check my refund status." Pause and listen to the reply. Verify the live transcript and timings.
3. After the first reply finishes, say "Actually, I need help changing my delivery address." Confirm both exchanges are part of one session.
4. During a subsequent spoken reply, speak again. Verify the old response stops and the transcript marks it interrupted before the replacement response. The browser detaches the old reply track on the trusted worker's interruption marker.
5. Mute, unmute, then end the call. The microphone and attached reply audio are closed and the gateway cancels its worker. Start another call to verify a fresh session and transcript.
6. Deny microphone permission in a fresh browser permission context. The page should return to the ready state with a permission message and no room provisioning. Use **Enable audio playback** if the browser requires an additional playback gesture.

The persistent microphone track is normalized and endpointed in the worker. Completed user/assistant pairs remain in bounded context for the same browser session; interrupted responses are excluded. The gateway bound is `MAX_CONCURRENT_SESSIONS` and each browser call uses the existing idle, speech, response, utterance and total-call limits. A browser tab closed without graceful cleanup may require the socket or timeout to be detected. Use headphones to evaluate real interruption without acoustic echo.

#### Optional repeatable headless Chromium test

Keep the local LiveKit server and gateway running. Install the Playwright browser if required (the SDK and test code are already in the project):

```sh
npm exec --prefix web -- playwright install chromium
python -m voiceresolve synthesize 'I want to check my refund status.' /tmp/vr18-first.wav
python -m voiceresolve synthesize 'Actually, I need help changing my delivery address.' /tmp/vr18-second.wav
VOICERESOLVE_FIRST_WAV=/tmp/vr18-first.wav VOICERESOLVE_SECOND_WAV=/tmp/vr18-second.wav npm run test:browser --prefix web
```

The test injects speech into a single synthetic browser microphone using Web Audio; the actual browser publishes it over WebRTC. The test checks two final transcripts and replies under one session, remote audio attachment, mute/unmute, clean end, scoped status authentication and simulated microphone permission denial. To test interruption during remote playback:

```sh
VOICERESOLVE_EXPECT_BARGE=1 VOICERESOLVE_FIRST_WAV=/tmp/vr18-first.wav VOICERESOLVE_SECOND_WAV=/tmp/vr18-second.wav npm run test:browser --prefix web
```

Set VOICERESOLVE_BROWSER_URL for a different gateway port. Set VOICERESOLVE_CHROMIUM_EXECUTABLE to a compatible installed Chromium executable to avoid a new browser download. The test also supports VOICERESOLVE_FAKE_AUDIO pointing to a timed WAV microphone fixture.

The observed end-to-end browser tests use synthetic microphone audio and headless Chromium. Real acoustic quality, device permissions and speaker interruption latency need developer acceptance.

Phase 2 interview questions: [PDF](output/pdf/VoiceResolve_Phase_2_Interview_Questions.pdf).

LiveKit reference: [Browser SDK](https://docs.livekit.io/reference/client-sdk-js/), [Microphone publishing](https://docs.livekit.io/transport/media/publish/).
