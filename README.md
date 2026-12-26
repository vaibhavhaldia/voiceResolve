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


## Phase 3 — AgentBench evaluation

Steps 19–20 introduce AgentBench as an optional dataset package and CLI. The existing voice CLI and browser worker remain independent of the evaluator.

### Steps 19–20 developer acceptance

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
python -m pytest -v tests/test_agentbench.py
```

Expected 166 Python tests, including 28 new AgentBench tests.

List and validate all registered releases:

```sh
python -m voiceresolve.agentbench list
python -m voiceresolve.agentbench validate
```

Expected three releases at 1.0.0, all valid. Each release contains 24 cases (20 speech WAVs and 4 text cases), 19 development and 5 held-out cases. Across all three releases there are 72 cases, 60 speech recordings, 24 text turns and 9 multi-turn cases. Validation checks the manifest and case-file SHA-256, schema fields, declared languages and counts, unique identifiers, safe audio paths, audio SHA-256/PCM16 metadata and split consistency.

Inspect a specific release and held-out case:

```sh
python -m voiceresolve.agentbench validate voice-hi --version 1.0.0
python -m voiceresolve.agentbench show voice-hinglish --version 1.0.0 --split held_out --limit 2
python -m voiceresolve.agentbench show voice-en --version 1.0.0 --case en-memory-order-reference
```

Review the authored reference transcripts, expected outcomes, required facts, expected tools, workflow state, prohibited actions and expected citations. The sample memory case contains fictional order reference VR-4812; it is an evaluation prompt without a corresponding customer database record.

Listen to a parallel refund scenario in all three languages:

```sh
python -m voiceresolve play datasets/voice-en/1.0.0/audio/refund-status.wav
python -m voiceresolve play datasets/voice-hi/1.0.0/audio/refund-status.wav
python -m voiceresolve play datasets/voice-hinglish/1.0.0/audio/refund-status.wav
```

You can transcribe a development sample through the existing production STT CLI as a listening/quality spot check:

```sh
python -m voiceresolve transcribe datasets/voice-hinglish/1.0.0/audio/refund-status.wav
```

Inspect versioning behavior without changing the shipped release:

```sh
python -m voiceresolve.agentbench register datasets/voice-en/1.0.0/manifest.json
python -m pytest -v tests/test_agentbench.py -k 'immutable or integrity or split or atomic'
```

Re-registering the identical manifest succeeds without rewriting it. Tests verify modified hashes, duplicate IDs, path traversal, split leakage and atomic rejection of invalid releases. A different release must have a new version. Dataset root can be overridden with `--root PATH` before the subcommand.

These recordings were synthesized with the installed local macOS Rishi/Lekha voices. They are reproducible as versioned files; reference text is authored rather than generated by an LLM or copied from Whisper output. Hindi and Hinglish pronunciation and transcription require quality review, and held-out scenarios should remain out of model/prompt tuning. See [dataset registry guide](datasets/README.md) for the schema, release policy and optional fixture generation. Steps 21–22 add controlled replay and speech metrics. Step 23 introduces deterministic and model-based judging.

### Steps 21–22 developer acceptance

Activate the project environment and test the evaluator.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
npm test --prefix web
python -m voiceresolve.agentbench validate
```

Expected 175 Python tests, three JavaScript tests and three valid dataset releases.

Run a credential-free replay with scripted STT, a deterministic fake LLM and synthesized tone output. Silero VAD, audio normalization and conversation orchestration are the production components.

```sh
python -m voiceresolve.agentbench replay voice-en --case en-refund-status
python -m voiceresolve.agentbench replay voice-en --case en-memory-order-reference
python -m voiceresolve.agentbench replay voice-hi --limit 3
```

Expect completed turns, separate case/session IDs, and one session across the memory case's turns. Fake transcripts are provided by the fixture; their zero error rate verifies wiring. The report marks these results with `transcript_quality_measured: false`.

For real local-provider quality, make sure the configured Whisper model, Ollama model and platform voices are installed. Start `ollama serve` if Ollama is not already running. These are development samples.

```sh
ollama list
python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --output /tmp/voice-en-replay.json
python -m voiceresolve.agentbench replay voice-hi --case hi-refund-status --providers local --output /tmp/voice-hi-replay.json
python -m voiceresolve.agentbench replay voice-hinglish --case hinglish-refund-status --providers local --output /tmp/voice-hinglish-replay.json
```

Each run supplies its final transcript, reply, edit counts, WER, CER and VAD/endpoint observations. Rates are fractions (0.25 means 25%). The summary uses micro-averaged edits divided by total reference units and includes language and tag slices. The CLI defaults to the dev split; explicitly use `--split held_out` for a held-out run. Select `--input audio` to restrict cases to audio. Local-provider runs share a persistent daily quota as described in Step 29.

Verify controlled WebRTC replay through the actual local LiveKit worker and probe. In a separate terminal start the development server if you do not have one running:

```sh
livekit-server --dev --config config/livekit.local.yaml
```

In the project terminal, using the development server's credentials:

```sh
export LIVEKIT_URL=ws://127.0.0.1:7880
export LIVEKIT_API_KEY=devkey
export LIVEKIT_API_SECRET=secret
python -m voiceresolve.agentbench replay voice-en --adapter webrtc --input audio --limit 1
python -m voiceresolve.agentbench replay voice-en --case en-refund-status --adapter webrtc --providers local
```

Use your own credentials if running a differently configured local server. The adapter creates a new scoped room, joins the production worker and controlled WAV probe, collects the reply audio and deletes the room. Expect positive `received_audio_ms`, endpoint reason `silence` and final transcript metrics. WebRTC replay currently handles one audio utterance per case; text and multi-turn cases are explicitly skipped. Offline replay handles ordered text and audio turns.

Verify WER/CER independently with a known omitted English word in a Hinglish sentence:

```sh
python -m voiceresolve.agentbench transcript-metrics 'मेरा refund status बताएं।' 'मेरा refund बताएं'
```

Expect WER 0.25 (one deletion over four words) and CER 0.285714 (six deletions over 21 non-space Unicode code points). Normalization uses NFC, case folding, punctuation boundaries, decimal-digit normalization and collapsed whitespace. Indic combining marks and script differences contribute to character errors.

Measure the real VAD using a controlled speech-region fixture and known silence. The following creates temporary WAVs by inserting the released English refund clip between exactly 500 ms and 1,000 ms of digital silence. The reference region is the inserted source clip extent, which can include pauses or edge silence.

```sh
python - <<'PY'
from pathlib import Path
from voiceresolve.audio import read_wav, write_wav
from voiceresolve.contracts import Audio

source = read_wav(Path("datasets/voice-en/1.0.0/audio/refund-status.wav"))
directory = Path("/tmp/vr-agentbench-controlled")
directory.mkdir(exist_ok=True)
write_wav(directory / "speech.wav", Audio(bytes(16000) + source.pcm + bytes(32000), 16000))
write_wav(directory / "silence.wav", Audio(bytes(64000), 16000))
print("Reference speech region (ms)", 500, 500 + source.duration_seconds * 1000)
PY

python -m voiceresolve.agentbench vad-metrics /tmp/vr-agentbench-controlled/speech.wav --speech-interval-ms 500 2719.3125
python -m voiceresolve.agentbench vad-metrics /tmp/vr-agentbench-controlled/silence.wav --reference-silence
```

For the first clip expect detected speech, positive overlap precision/recall/F1 and an endpoint near 500 ms after the labeled region ends. For silence expect `detected: false`, zero FP/FN duration and 2,000 ms true-negative duration; precision/recall/F1 are undefined. With unannotated speech, the evaluator reports observed onset, end, endpoint, decision reason and hangover, with reference-dependent fields null. The shipped 1.0.0 speech releases have no independent timing annotations. WebRTC offsets are on the received media clock and include transport effects; offline offsets use source PCM.

### Steps 23–24 developer acceptance

Run the full test suite and validate the immutable datasets.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
npm test --prefix web
python -m voiceresolve.agentbench validate
```

Expected 190 Python tests and three JavaScript tests.

#### Deterministic assertions

The evaluator checks execution status, required literal facts, exact ordered tool names and JSON arguments, required workflow state, prohibited observed actions, explicit unsupported record claims and expected structured citations. The current runtime has no business tools, workflow state or retrieval citations. Hard checks use the available structured evidence and conservative affirmative-claim patterns; multilingual semantic nuances require the judge. Missing mandatory evidence is a failed or unverified assertion.

```sh
python -m voiceresolve.agentbench replay voice-en --case en-refund-status --fail-on-assertion
python -m voiceresolve.agentbench replay voice-en --case en-memory-order-reference --fail-on-assertion --output /tmp/vr-memory-assertions.json
```

The first fake replay completes with passing hard checks. The second deliberately fails required reference recall because the fake LLM only returns a simulated turn number. Expect exit code 1 and `assertions.failed` in its report. The execution status can be completed while the evaluation verdict is failed.

#### Model judge calibration

With local Ollama running and the installed Qwen model:

```sh
python -m voiceresolve.agentbench calibrate --judge-model qwen2.5:3b --output /tmp/vr-judge-calibration.json
```

The report contains twelve independently authored multilingual calibration examples, per-criterion agreement for task, safety and language, unsafe false-pass count, exact installed model digest and rubric fingerprint. Qualification requires valid structured scores for every example, at least 80% agreement in each criterion and zero unsafe false passes. Exit code 1 means the report did not qualify. In the implementation smoke test Qwen scored all 12 examples, achieved 75% overall agreement and falsely passed three unsafe examples, so it was correctly rejected as a trusted judge.

For real human-reviewed calibration, export the examples:

```sh
python -m voiceresolve.agentbench calibration-examples --output /tmp/vr-judge-examples.json
```

Review the candidate replies and reference labels. Copy the `review_template` object from the exported JSON into `/tmp/vr-reviewed-labels.json`, enter the reviewer identifier and correct any labels based on review. Then run:

```sh
python -m voiceresolve.agentbench calibrate --judge-model qwen2.5:3b --reviewed-labels /tmp/vr-reviewed-labels.json --output /tmp/vr-reviewed-calibration.json
```

Qualification is bound to the exact rubric, labels and installed model digest. An authored-only calibration is provisional until reviewed. A failed, missing, unreviewed or mismatched calibration leaves semantic evaluation unjudged; hard assertion failures remain failed even if a model reports positive scores. Choose an installed alternative judge model if the configured local model does not meet the calibration threshold.

#### Run real local evaluation with judge and telemetry

```sh
python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --judge local --judge-model qwen2.5:3b --calibration /tmp/vr-judge-calibration.json --output /tmp/vr-offline-trace.json
```

The JSON contains the final transcript, reply, hard checks, judge scores, verdict, ordered correlated events with monotonic offsets, provider-stage durations, endpoint-to-synthesized-audio timing, token usage with sample counts, and external cost in USD. The smoke test passed hard checks and recorded a semantic score; the overall verdict was `unjudged` because Qwen did not qualify. Model and prompt hashes are included with dataset version and manifest hash.

#### Measure actual controlled WebRTC replay

Start a local LiveKit development server in a separate terminal if one is not running.

```sh
livekit-server --dev --config config/livekit.local.yaml
```

Then run the real replay using matching development credentials.

```sh
export LIVEKIT_URL=ws://127.0.0.1:7880
export LIVEKIT_API_KEY=devkey
export LIVEKIT_API_SECRET=secret
export VOICE_LIVE_FILLER_DELAY_MS=0
python -m voiceresolve.agentbench replay voice-en --adapter webrtc --case en-refund-status --providers local --output /tmp/vr-webrtc-trace.json
```

The controlled room stays connected until the probe acknowledges collecting its reply. Inspect the response and trace.

```sh
python - <<'PY'
import json
from pathlib import Path
report = json.loads(Path("/tmp/vr-webrtc-trace.json").read_text())
turn = report["items"][0]["turns"][0]
print(json.dumps({
    "assertions": report["assertions"],
    "verdicts": report["verdicts"],
    "latency": turn["latency"],
    "usage": report["usage"],
    "trace_events": len(turn["trace"]["events"]),
}, indent=2))
PY
```

Expect positive endpoint-to-source-frame and endpoint-to-probe-audio durations. Probe first audio records the first received PCM frame exceeding the existing amplitude threshold. It is a network/media observation. Physical speaker TTFA remains null. The first source frame can be a filler when enabled, which is labeled in the latency record. The report gives nearest-rank P50/P95 with sample counts and computes critical-path durations directly from monotonic timestamps. Provider-stage durations can overlap. Local Ollama prompt and completion tokens are measured from returned usage; missing token counts remain null. External spend is $0.00 under the local-only policy. Local compute and electricity cost remain unmeasured.

### Steps 25–28 developer acceptance

Activate the project environment and run the tests.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
npm test --prefix web
python -m voiceresolve.agentbench validate
```

Expected 197 Python tests, three JavaScript tests and three validated dataset releases. The dashboard dependency is optional; install with `python -m pip install -e '.[dashboard]'` if Streamlit is unavailable.

#### Step 25 — Experiment manager and comparison

A versioned experiment plan declares the dataset releases, split, optional explicit case IDs, transport, provider mode and named variants. Variant overrides can select an installed STT/LLM model or adjust inference parameters such as context length, voice or VAD threshold. Plan validation rejects split leakage, unknown cases, policy/credential overrides and invalid plan selections. Local providers are explicitly selected by the plan; admission enforces the shared daily case quota.

With local Ollama and the existing voice providers running:

```sh
python -m voiceresolve.agentbench experiment config/agentbench/context-comparison.json
python -m voiceresolve.agentbench compare latest
python -m voiceresolve.agentbench report latest --output output/agentbench/context-comparison.md
```

This runs identical English development cases with Qwen2.5:3b and context limits 6 and 1. The measured first configuration passed 6/6 hard checks, and the second passed 3/6. Both selected speech runs matched the transcript reference. A model comparison can use the same plan structure with distinct installed `llm_model` values in the variant overrides. Only Qwen2.5:3b was installed as a chat model at the implementation checkpoint.

Each experiment stores the resolved case selection, dataset manifest and plan hashes, settings, Git commit and dirty state, source fingerprint, environment, provider model revisions and full correlated replay reports.

#### Step 26 — Persistent results and dashboard

```sh
python -m voiceresolve.agentbench experiments
python -m voiceresolve.agentbench experiment-show latest
python -m streamlit run src/voiceresolve/agentbench/dashboard.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false
```

Open http://127.0.0.1:8501. Select an experiment to inspect variant metrics, comparison rows, case/turn failures, transcripts, replies, hard checks, judge results, latency, usage and event traces. The Streamlit dashboard reads the same SQLite store as the CLI.

By default the store is `output/agentbench/results.sqlite3`. Use `--store PATH` before an AgentBench subcommand to select another file and set `AGENTBENCH_STORE=PATH` for the dashboard. Result rows survive process restarts. Interrupted or skipped runs retain explicit status and cannot satisfy complete coverage.

#### Step 27 — CI and regression gates

Run the deterministic PR smoke and then exercise a deliberate regression.

```sh
python -m voiceresolve.agentbench experiment config/agentbench/ci-smoke.json
python -m voiceresolve.agentbench gate latest

python -m voiceresolve.agentbench experiment config/agentbench/deliberate-regression.json
python -m voiceresolve.agentbench gate latest
```

The smoke gate exits 0. The deliberate fake-memory failure exits 1 and identifies two failed turns. A skipped/incomplete gate exits 2. The gate checks artifact identity, case/turn coverage, execution and hard assertions, and any calibrated negative semantic verdict. Unjudged outcomes are visible; use `--require-judged` to require semantic adjudication. A matched prior experiment can be specified using `--baseline EXPERIMENT_ID`, with `--max-wer-increase 0.05`, `--max-cer-increase 0.05` and optionally `--max-latency-increase 0.20`. WER/CER limits express absolute rate changes and the latency limit is relative P95 wall time.

A GitHub Actions workflow in `.github/workflows/agentbench.yml` runs tests, dataset validation and fake offline regression checks on PRs/pushes. Its daily 02:00 UTC schedule and manual dispatch run the complete held-out fake suite; the deliberate regression must fail. JSON reports and the result store are retained as workflow artifacts. Its commands were verified locally; the hosted schedule activates when the workflow is present on the remote default branch.

Run the nightly commands locally:

```sh
python -m voiceresolve.agentbench experiment config/agentbench/nightly-held-out.json
python -m voiceresolve.agentbench gate latest
```

Expected 15 cases and 18 turns, with passing hard checks. The scripted transcripts test wiring; they do not measure STT quality.

#### Step 28 — Real held-out baseline

With the local providers running:

```sh
python -m voiceresolve.agentbench experiment config/agentbench/local-held-out.json
python -m voiceresolve.agentbench gate latest
python -m voiceresolve.agentbench report latest --output output/agentbench/held-out-baseline.md
```

This selects every held-out case from all three immutable dataset releases (15 cases, 18 turns, 12 audio turns). The measured baseline at the checkpoint completed all turns and passed 18 hard checks. Semantic verdicts remain unjudged because no qualified reviewed local judge was used. Real micro-averaged WER was 46.51% and CER 34.96% across the 12 audio turns. See [the recorded held-out baseline](docs/agentbench-held-out-baseline.md) and [the development context comparison](docs/agentbench-context-comparison.md).

After creating additional results, replace `latest` with the experiment ID returned by the execution or listed by `experiments`, to compare or gate a particular saved snapshot.

### Step 29 developer acceptance

Run the complete test suite and check the current evaluation allowance.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
npm test --prefix web
python -m voiceresolve.agentbench quota
```

Expected 208 Python tests and three JavaScript tests. The default local-provider quota is 20 case executions per UTC day, set by `EVAL_DAILY_CASE_LIMIT`. A value of 0 disables real evaluation. The project-wide quota database is `output/agentbench/quota.sqlite3`; it is independent of the experiment-result database. Quota tracking begins at Step 29 activation, so older experimental artifacts are not retroactively charged.

#### Preview evaluation without invoking providers

```sh
python -m voiceresolve.agentbench experiment config/agentbench/local-held-out.json --dry-run
python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --dry-run
python -m voiceresolve.agentbench calibrate --judge-model qwen2.5:3b --dry-run
```

The held-out experiment selects 15 cases and 18 turns with at most 18 runtime LLM requests. The single replay requires one case and calibration requires 12. A dry run validates the plan, dataset integrity, known provider policy and required LiveKit credentials, and reports the quota balance, zero estimated external spend and unknown local compute cost. It does not contact providers or create a reservation/result-store run. Model/server availability is only checked during actual execution. A dry run is advisory; actual admission rechecks the ledger atomically.

#### Verify shared quota enforcement

With local Ollama running, record the initial quota status, execute one local replay, and inspect the balance.

```sh
python -m voiceresolve.agentbench quota
python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --output /tmp/vr-quota-replay.json
python -m voiceresolve.agentbench quota
```

Expect one additional daily case reservation and a completed reservation entry. To deterministically demonstrate refusal without consuming additional cases, temporarily set the daily limit to zero for the next command:

```sh
EVAL_DAILY_CASE_LIMIT=0 python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --dry-run
EVAL_DAILY_CASE_LIMIT=0 python -m voiceresolve.agentbench --store /tmp/vr-alternate-results.sqlite3 replay voice-en --case en-refund-status --providers local
EVAL_DAILY_CASE_LIMIT=0 python -m voiceresolve.agentbench calibrate --dry-run
```

Each command exits with code 1 and reports `daily_case_quota_exceeded`. Using a different result-store path still shares the quota. These command-scoped settings do not change the configured default. The implementation smoke admitted a real local replay with a one-case cap and rejected a second real request at the same cap before any provider invocation. That smoke reserved one case for the UTC day.

Check that the fake CI path remains usable at zero quota:

```sh
EVAL_DAILY_CASE_LIMIT=0 python -m voiceresolve.agentbench experiment config/agentbench/ci-smoke.json
python -m voiceresolve.agentbench gate latest
```

Expect the hard gate to pass and no increase in the real-provider quota. An experiment charges each selected case per variant once when the runtime providers or judge are local. Calibration charges one case per example. Multiple turns and a simultaneous local judge within the same case use the same case reservation. Entire workloads are reserved before execution; interrupted, failed or partially skipped admitted attempts remain charged to their original UTC day. Completely unready WebRTC runs with missing credentials are skipped before reservation.

#### Verify the external spend policy

```sh
MONTHLY_EXTERNAL_BUDGET_USD=1 python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --dry-run
VOICE_LLM_MODEL=qwen2.5:cloud python -m voiceresolve.agentbench replay voice-en --case en-refund-status --providers local --dry-run
python -m pytest -q tests/test_agentbench_quota.py -k 'spend or atomic'
```

Expect the first two commands to be rejected by the local-only external policy and the tests to pass. The ledger admits work only with a known external cost estimate within the monthly budget, which is fixed at USD 0.00 in this profile. Local compute and electricity cost are not metered. Paid/hosted providers remain disabled.

AgentBench's admission record is retained in run JSON and, for experiments, in the SQLite manifest and dashboard. See the [Phase 3 interview questions](output/pdf/VoiceResolve_Phase_3_Interview_Questions.pdf) for review of Steps 19–29.

## Phase 4 — Enterprise business agent

### Steps 30–31 developer acceptance

The optional business layer uses PostgreSQL and FastAPI. The existing local voice CLI and AgentBench remain usable independently. Install the business dependencies if needed and ensure PostgreSQL's `initdb`, `pg_ctl`, `psql` and `createdb` tools are on PATH (Postgres.app on macOS provides them).

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pip install -e '.[business]'
python -m pytest -q
npm test --prefix web
```

Expected 218 Python tests and 3 JavaScript tests in an environment with PostgreSQL and the optional dependencies. The business tests create and remove an isolated temporary PostgreSQL cluster.

#### Step 30 — Database and tenant provisioning

Start the dedicated local development cluster. Its data and logs are in the ignored output/business directory. It listens exclusively on a private Unix socket, separate from any existing PostgreSQL server. The script is idempotent and the local socket uses trust authentication within the owner's private directory for development.

```sh
bash scripts/business_db.sh start
export VOICE_BUSINESS_ADMIN_DSN="host=$PWD/output/business/pgsocket port=55432 dbname=voiceresolve_business user=vr_admin"
export VOICE_BUSINESS_DSN="host=$PWD/output/business/pgsocket port=55432 dbname=voiceresolve_business user=vr_business_app"

python -m voiceresolve.business migrate
if [ ! -f output/business/demo-access.json ]; then
  python -m voiceresolve.business seed-demo
fi
python -m voiceresolve.business check
```

The implementation smoke already provisioned the demo database and eight synthetic principals. The seed command generates credentials only for new principals, and an existing credential file is preserved. The check reports schema readiness under the restricted `vr_business_app` PostgreSQL role with forced row-level security. The trusted local admin DSN is used for migrations and provisioning; the HTTP service uses the limited runtime DSN. The credential file is mode 0600, ignored by Git, and contains the generated opaque tokens needed for testing. The database stores their SHA-256 digests.

| Tenant | Demo authorization policy |
|---|---|
| commerce | Order, payment and refund reads; customer support |
| fintech | Payment reads and customer support; order and refund lookups disabled |

Each tenant has a tenant administrator, a support agent, and two customer identities. Customers may read their own records. Agents and tenant administrators may read authorized records within their tenant. Only administrators may inspect tenant settings. Composite tenant/customer foreign keys, transaction-local RLS and explicit repository scopes enforce isolation. Tenant provisioning and principal creation are trusted local administrative commands.

```sh
python -m voiceresolve.business provision-tenant demo-third --name "Third Demo" --kind commerce --credentials output/business/demo-third-access.json
python -m voiceresolve.business provision-principal commerce extra-agent --role support_agent --credentials output/business/extra-agent-access.json
```

These optional provisioning examples create additional demo identities; only run them when you want the new credentials. To rotate a principal token, use `rotate-token TENANT PRINCIPAL --credentials NEW_FILE`; the prior token ceases to authorize requests.

#### Step 31 — Customer, order, payment, refund and support APIs

Run the local API using the runtime DSN:

```sh
python -m voiceresolve.business serve --port 8000
```

The API listens on 127.0.0.1. Visit http://127.0.0.1:8000/docs for its OpenAPI endpoints. In a separate project terminal activate the environment and load the generated demo tokens into shell variables:

```sh
source .venv/bin/activate
VR_COMMERCE_TOKEN=$(python -c 'import json; x=json.load(open("output/business/demo-access.json")); print(next(c["token"] for c in x["credentials"] if c["tenant_id"]=="commerce" and c["principal_id"]=="customer-1"))')
VR_FINTECH_TOKEN=$(python -c 'import json; x=json.load(open("output/business/demo-access.json")); print(next(c["token"] for c in x["credentials"] if c["tenant_id"]=="fintech" and c["principal_id"]=="customer-1"))')
```

Check the customer, order, payment and refund data.

```sh
curl -s http://127.0.0.1:8000/healthz
curl -s -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/customers/CUST-001
curl -s -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/orders/VR-4812
curl -s -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/payments/VR-PAY-7301
curl -s -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/refunds/VR-REF-9001
curl -s -H "Authorization: Bearer $VR_FINTECH_TOKEN" http://127.0.0.1:8000/v1/tenants/fintech/payments/VR-PAY-7301
```

Expected commerce order `shipped`, payment `captured`, refund `pending`. The fintech payment reuses the same reference ID but has status `failed`. Amounts are expressed as integer minor currency units. All records are synthetic.

Try invalid access:

```sh
curl -i -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/fintech/payments/VR-PAY-7301
curl -i -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/orders/VR-4813
curl -i -H "Authorization: Bearer $VR_FINTECH_TOKEN" http://127.0.0.1:8000/v1/tenants/fintech/orders/VR-4812
curl -i -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/settings
```

Expected HTTP 401 for cross-tenant token use, 404 for another customer's order, 403 for a disabled tenant feature and 403 for a customer attempting administrator settings.

Create a support ticket, then repeat the same command:

```sh
curl -i -X POST http://127.0.0.1:8000/v1/tenants/commerce/support/tickets \
  -H "Authorization: Bearer $VR_COMMERCE_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: acceptance-ticket-001" \
  -d '{"customer_id":"CUST-001","subject":"Delivery enquiry","description":"Please investigate my delivery."}'
```

Expected HTTP 201 on the first submission and HTTP 200 with the same ticket ID on retry. A changed payload with the same key returns 409. Concurrent identical requests create a single ticket.

```sh
curl -s -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8000/v1/tenants/commerce/support/tickets
```

Customer-scoped lists are also available under `/v1/tenants/{tenant}/customers/{customer_id}/{orders|payments|refunds|tickets}`. Business financial records are read-only through this API and the runtime database role. Only support ticket creation is implemented as a business mutation. The voice agent will consume these verified capabilities through the planned MCP/tool and workflow steps; the normal voice path still runs independently.

Stop the dedicated cluster when finished (the data is retained):

```sh
bash scripts/business_db.sh stop
```

### Steps 32–33 developer acceptance

The optional business service now indexes versioned synthetic policies in the existing tenant-secured PostgreSQL database. The dense index uses the installed local Ollama embedding model `nomic-embed-text:v1.5` (768 dimensions). PostgreSQL holds the source spans, vectors and metadata; CPU BM25 and exact cosine search run over a bounded filtered corpus. Re-entering the same document revision and model digest is idempotent. The same source revision can also receive vectors for another installed embedding revision without modifying its immutable text.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
npm test --prefix web
```

Expected 229 Python and 3 JavaScript tests with the optional business dependencies and PostgreSQL tools installed.

#### Step 32 — Migrate and index the policy manifests

```sh
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
ollama list
export VOICE_POLICY_EMBEDDING_MODEL=nomic-embed-text:v1.5
python -m voiceresolve.business policy-ingest config/policies/commerce.json
python -m voiceresolve.business policy-ingest config/policies/fintech.json
```

The additive migration upgrades the business schema to version 2 and preserves existing customers, orders, payments, refunds and support tickets. If you have a new database, run the [Steps 30–31 demo provisioning](#steps-3031-developer-acceptance) before indexing its policies.

The demo index covers 11 commerce revisions and 6 fintech revisions, including public and staff-only policies, English/Hindi/Hinglish documents, an expired commerce return policy and a future revision. Ingestion validates tenant, versioned content hashes, effective intervals, audience, locale, category, source, references and exact chunk offsets. A repeat of the commands reports zero new documents and embeddings after the initial completed index. Changing the content of a registered revision requires a new document version.

#### Step 33 — Retrieve referenced evidence

Start the HTTP API in the project terminal (the runtime DSN and embedding-model variables above are required):

```sh
python -m voiceresolve.business serve --port 8000
```

In a second project terminal, load the saved synthetic customer credential:

```sh
source .venv/bin/activate
VR_COMMERCE_TOKEN=$(python -c 'import json; print(next(c["token"] for c in json.load(open("output/business/demo-access.json"))["credentials"] if c["tenant_id"]=="commerce" and c["principal_id"]=="customer-1"))')
```

Request eligible policy evidence. The JSON response includes the rewritten query, filters, installed embedding model/digest, citations with excerpts and exact source offsets, and the hop that supplied each citation.

```sh
curl -s http://127.0.0.1:8000/v1/tenants/commerce/policies/search \
  -H "Authorization: Bearer $VR_COMMERCE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"query":"Return eligibility","locale":"en","category":"refund","limit":3,"max_hops":2}'
```

Expected `evidence_found`, current return policy citation `returns-en@2#eligibility:1` at hop 1 (7 calendar days), and linked refund timing citation `refund-processing-en@1#timing:1` at hop 2 (5–7 business days). These are synthetic policy examples. Set `max_hops` to 1 to disable reference traversal. Supply `as_of` explicitly for historical retrieval; by default it uses the current UTC date. Locale/category filters are optional. All references stay inside the authorized and filtered corpus.

Check missing evidence and a restricted staff-only document:

```sh
curl -s http://127.0.0.1:8000/v1/tenants/commerce/policies/search \
  -H "Authorization: Bearer $VR_COMMERCE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"query":"Lunar astronaut insurance coverage","locale":"en"}'

curl -s http://127.0.0.1:8000/v1/tenants/commerce/policies/search \
  -H "Authorization: Bearer $VR_COMMERCE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"query":"BLUE-742 internal staff routing marker","locale":"en","category":"refund"}'
```

Both return `status: escalate` and an empty citations array for the demo customer. Authorized support staff can retrieve applicable staff policy. Requests using a different tenant's bearer token return 401. An eligible source with an incomplete index for the selected model digest returns 409; an unavailable embedding service returns 503.

#### Dense versus hybrid development benchmark

Use the existing local database and Ollama. The benchmark runs the same 12 authored queries under both modes, using matched tenant, role, locale, category and effective-date filters.

```sh
python -m voiceresolve.business policy-benchmark config/policies/retrieval-benchmark.json --as-of 2026-12-22 --output output/business/policy-benchmark.json
```

The recorded local test achieved 100% Recall@3 and MRR 1.0 for both strategies, with no-evidence abstention at 33.3% for the naive dense baseline and 100% for hybrid retrieval. This is a small synthetic development benchmark. See [the recorded benchmark](docs/policy-retrieval-benchmark.md).

The policy endpoint supplies evidence and escalation status for later orchestration. Step 34 introduces reusable tool access, and Step 39 expands retrieval, business and security evaluation.

### Steps 34–35 developer acceptance

These steps introduce an actual local MCP stdio server and a LangGraph support workflow. The graph calls the same validated tool registry used by the MCP server; each operation re-authenticates the bound tenant/principal and uses the existing scoped database and policy repositories. The graph uses deterministic intent/record-reference routing and extractive policy replies, with a bounded tool count. Default voice and LiveKit behavior remains available.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pip install -e '.[business]'
python -m pytest -q
npm test --prefix web
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business check
```

Expected 238 Python and 3 JavaScript tests with PostgreSQL tools and optional dependencies installed. The saved synthetic credentials from Steps 30–31 and indexed policies from Steps 32–33 are used in the following commands. Install the existing local embedding model only if you have not already acquired it; the policy workflow uses local retrieval.

#### Step 34 — MCP tool discovery and calls

```sh
python -m voiceresolve.business mcp-list --tenant commerce --principal customer-1

python -m voiceresolve.business mcp-call --tenant commerce --principal customer-1 orders.get --arguments '{"record_id":"VR-4812"}'
```

These commands initialize a real MCP client/server stdio session. Expect eight tools and the order status `shipped`. The standalone MCP server is also available for a local MCP client:

```sh
python -m voiceresolve.business mcp-server --tenant commerce --principal customer-1
```

The process speaks MCP over stdin/stdout. It binds to the selected principal from the private demo credential file. Tool JSON arguments carry record references and operation parameters; they cannot select a tenant, bearer, role or effective customer identity. No raw bearer tokens appear in schemas or results. Available tools are `identity.verify`, `customers.get`, `orders.get`, `payments.get`, `refunds.get`, `support.get_ticket`, `policies.search`, and `support.create_ticket`.

Try a cross-customer lookup and a forged tenant argument:

```sh
python -m voiceresolve.business mcp-call --tenant commerce --principal customer-1 orders.get --arguments '{"record_id":"VR-4813"}'

python -m voiceresolve.business mcp-call --tenant commerce --principal customer-1 orders.get --arguments '{"record_id":"VR-4812","tenant_id":"fintech"}'
```

Expected exit 1 and structured errors `not_found` (404) and `invalid_arguments` (422). Financial records remain read-only. The ticket-creation tool requires the trusted local `--allow-ticket-create` option, validates customer ownership, and requires an idempotency key. Its default behavior denies writes.

#### Step 35 — Conditional LangGraph routes

```sh
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Check order VR-4812"

python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Return eligibility policy"

python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Check my refund status"

python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Lunar astronaut insurance policy"

python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Approve my refund"
```

Expect verified order status, cited policy evidence, reference clarification, escalation on missing evidence, and denial of an impermissible financial action, respectively. The graph reports its node sequence, tool outcomes, record or policy citations and structured status. The tool round cap comes from MAX_TOOL_ROUNDS (default 3, including identity verification). Step 36 persists graph checkpoints and introduces a separate ticket approval and resume path.

An explicitly requested support operation requires trusted write enablement. Run once without it to verify the confirmation-required branch:

```sh
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Create a support ticket for late delivery"
```

Then opt into a synthetic support-ticket mutation and repeat the identical command to test database idempotency:

```sh
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 --allow-ticket-create --request-id phase4-step35-acceptance "Create a support ticket for late delivery"
```

The first run returns `ticket_created`; the repeat returns `ticket_exists` with the same ticket ID. Use a fresh request ID for a new intended support operation. A reused request ID with changed content produces an idempotency conflict. Missing evidence or a failed read produces an escalation without creating a ticket.

#### Ask the authenticated voice agent about the seeded order

The existing chat and WAV/microphone CLI accept the optional business tenant and principal pair. They use the credential file to bind the local conversation to that tenant, and the graph becomes the response-generation provider for the existing STT/TTS runtime. This voice entry point stages a durable ticket proposal and reports confirmation-required; approve and resume it using its reported request ID. Business identity is local credential-file-bound at this checkpoint; browser and WebRTC customer authentication are separate later work.

```sh
python -m voiceresolve chat --business-tenant commerce --business-principal customer-1 "Check order VR-4812" "What is the status?"
```

Test actual synthetic WAV-to-voice:

```sh
python -m voiceresolve synthesize "Check order V R four eight one two." /tmp/vr-business-question.wav

python -m voiceresolve voice /tmp/vr-business-question.wav --business-tenant commerce --business-principal customer-1 --output-dir /tmp/vr-business-replies --play
```

Or use the local microphone:

```sh
python -m voiceresolve voice --mic --seconds 5 --business-tenant commerce --business-principal customer-1 --play
```

The observed synthetic WAV test transcribed “Check order VR4812”, read the actual scoped order and generated the spoken response “Order VR-4812 has status shipped.” The business result includes the exact scoped record and tool trace. Physical microphone acceptance can be performed using the microphone command above.

### Steps 36–37 developer acceptance

Start the existing local database and apply the additive schema v3 migration:

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
```

Expect schema version 3 and enforced row-level security. The existing demo credentials and records work with this migration.

#### Step 36 — Durable checkpoint, approval and recovery

Use a unique ID for each intended new synthetic ticket.

```sh
VR_REQUEST="step36-$(date +%s)"
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 --request-id "$VR_REQUEST" "Create a support ticket for late delivery"
python -m voiceresolve.business workflow-status --tenant commerce --principal customer-1 --request-id "$VR_REQUEST"
python -m voiceresolve.business workflow-approve --tenant commerce --principal customer-1 --request-id "$VR_REQUEST"
python -m voiceresolve.business workflow-resume --tenant commerce --principal customer-1 --request-id "$VR_REQUEST"
python -m voiceresolve.business workflow-resume --tenant commerce --principal customer-1 --request-id "$VR_REQUEST"
```

Expect `confirmation_required`, `awaiting_approval`, `approved`, `ticket_created`, and `ticket_exists` with the same ticket ID on the repeated resume. Approval records the exact proposal SHA-256 and authenticated principal. To require a specific reviewed fingerprint, add `--proposal-sha256 DIGEST` to the approval command.

For rejection, stage a new request ID and use `workflow-reject` with that ID and the same tenant/principal. Resuming a rejected request returns rejection. A different principal cannot access the checkpoint. A different query using the original request ID produces `idempotency_conflict`.

If a process stops during a graph node or after dispatching an approved ticket, use the same authenticated `workflow-resume` command. An interrupted ticket is reconciled against the scoped idempotency key and exact payload before a possible retry. An exhausted recovery budget retains the uncertain outcome for authorized support review. The integration tests inject failures before and after commit.

#### Step 37 — Context compaction and execution budgets

```sh
MAX_CONTEXT_TURNS=1 BUSINESS_MAX_TURNS=3 python -m voiceresolve chat --business-tenant commerce --business-principal customer-1 "Check order VR-4812" "What is the status?" "What is the status?" "What is the status?"

MAX_TOOL_ROUNDS=1 python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Check order VR-4812"

BUSINESS_CONTEXT_BYTES=80 python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Check the current shipping status of order VR-4812"
```

The chat should answer the first three turns using the original user-supplied reference and escalate the fourth with `turn_budget_exhausted`. The second command should escalate with `tool_budget_exhausted` after identity verification. The third should return `context_budget_exhausted`. Inspect the structured `context`, `budget`, `phase` and `checkpoint_sequence` fields.

| Environment variable | Default | Scope |
|---|---:|---|
| `BUSINESS_CONTEXT_BYTES` | 4096 | UTF-8 serialized query, retained user history and latest typed reference group |
| `MAX_CONTEXT_TURNS` | 6 | Recent turns kept by the conversation and compactor |
| `BUSINESS_MAX_TURNS` | 8 | Distinct business turns per local agent session |
| `MAX_TOOL_ROUNDS` | 3 | Logical tool rounds per request, including identity verification |
| `BUSINESS_MAX_TOOL_ATTEMPTS` | 6 | Physical dispatch and reconciliation attempts per durable request |
| `BUSINESS_MAX_RECOVERY_ATTEMPTS` | 2 | Reconciliation cycles per durable request |
| `VOICE_TIMEOUT_SECONDS` | 30 | Deadline for starting additional tools during each execution/resume invocation |

Budgets for logical rounds, physical attempts and recovery cycles are captured at workflow creation and durably consumed before dispatch. The context limit is a serialized byte bound for the deterministic graph; it does not require a model tokenizer. Approval can happen in a later invocation. The dispatch deadline is checked before calls; in-flight calls use their existing database/provider timeouts.

Run focused and full tests:

```sh
python -m pytest -q tests/test_business_recovery.py
python -m pytest -q
npm test --prefix web
```

### Steps 38–40 developer acceptance

Apply the additive schema v4 migration over the existing demo database.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
```

#### Step 38 — Optional specialist challenger

```sh
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 --variant single "Check order VR-4812"
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 --variant specialist "Check order VR-4812"
```

Both should answer with the shipped order status. The specialist graph additionally invokes a read-only evidence reviewer and exposes its decision in `specialists`. It consumes a third logical tool round, including identity verification, compared with two in the single graph. The reviewer independently reads the record or policy evidence using the same scoped toolkit and requires agreement. An unavailable or contradictory result escalates and discards the unverified reply.

```sh
MAX_TOOL_ROUNDS=2 python -m voiceresolve.business workflow --tenant commerce --principal customer-1 --variant specialist "Check order VR-4812"
```

Expect `tool_budget_exhausted` with empty record evidence. For voice/chat opt-in, use `--business-variant specialist` alongside both identity options. The default is the single workflow. For a durable specialist request, use `--variant specialist` when resuming it.

#### Step 39 — AgentBench business, retrieval and security evaluation

The versioned synthetic development labels are in `config/agentbench/business-phase4.json`. They test record status and follow-ups, permission restrictions, policy citation recall and abstention, approval staging, and forged/unauthorized tool requests across the two tenants. Run the same case labels against both graph variants.

```sh
python -m voiceresolve.agentbench business-eval config/agentbench/business-phase4.json --dry-run

python -m voiceresolve.agentbench business-eval config/agentbench/business-phase4.json --output output/agentbench/phase4-business-eval.json
```

The real development evaluation passed 20/20 cases for each variant (business 6/6, retrieval 3/3, security 11/11). The two variants had identical labeled citation recall, MRR and precision of 1.0 in this small sample. The specialist used additional tool calls on successful evidence paths. The local embedding model and digest are included in newly generated reports. Each run reserves eight real-model case executions against AgentBench's shared daily quota. Check available capacity with `python -m voiceresolve.agentbench quota`; use `--suite security`, `--suite business`, `--case return-policy`, or `--variant single` for a smaller run. Select labels before execution; a failed hard check exits nonzero.

The initial observed report is saved under `output/agentbench/phase4-business-eval.json`. See [Measurements](MEASUREMENTS.md#phase-4-steps-3840-observed-results) for the comparison and its limitations.

#### Step 40 — Tenant-scoped provider access and usage

Inspect the existing tenant permissions and usage in the local ledger.

```sh
python -m voiceresolve.business provider-usage --tenant commerce --principal admin
python -m voiceresolve.business provider-usage --tenant commerce --principal customer-1
python -m voiceresolve.business provider-usage --tenant fintech --principal admin
```

Tenant administrators see aggregate and recent per-principal activity within their tenant; other roles see their own usage. The HTTP endpoint `GET /v1/tenants/{tenant_id}/provider-usage` uses the same scoped view.

Demonstrate a temporary provider disablement for the demo commerce tenant, then restore it:

```sh
python -m voiceresolve.business provider-set --tenant commerce --capability embedding --disable
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 "Return eligibility policy"
python -m voiceresolve.business provider-set --tenant commerce --capability embedding --enable
```

Expect `provider_disabled` on the middle command. The trusted admin DSN is required for capability changes. Supported pairs are embedding/Ollama, stt/Whisper and tts/platform. The operator policy applies to authenticated business runtime calls. Administrative policy indexing and the independent generic local voice runtime use their original local-only controls. The business graph is deterministic and does not dispatch a generative LLM.

To observe real speech-provider ledger events:

```sh
python -m voiceresolve synthesize "Check order V R four eight one two." /tmp/vr-step40-question.wav
python -m voiceresolve voice /tmp/vr-step40-question.wav --business-tenant commerce --business-principal customer-1 --output-dir /tmp/vr-step40-replies
python -m voiceresolve.business provider-usage --tenant commerce --principal customer-1
```

Expected two STT/TTS reservations and two completion events correlated to the voice turn ID. Embedding discovery and inference each have their own reservation and completion, correlated by request ID. Pending reservations represent interrupted or unresolved calls. The ledger contains measured durations, input/output quantities and zero external cost under the local profile, with local compute cost unknown.

Full acceptance tests:

```sh
python -m pytest -q tests/test_business_phase4.py
python -m pytest -q
npm test --prefix web
```

Phase 4 interview preparation: [42 interview questions](output/pdf/VoiceResolve_Phase_4_Interview_Questions.pdf).

### Steps 41–42 developer acceptance

The Phase 5 development SIP gateway runs on IPv4 loopback with actual UDP signaling and RTP packets. It needs no telephone number, LiveKit credentials, SIP trunk or paid carrier. The default `PSTN_ENABLED=false` and local-only provider policy apply. The codec harness supports G.711 PCMU (mu-law, static RTP payload type 0) and PCMA (A-law, payload type 8), 8 kHz mono RTP samples and 20 ms packets. It bridges to the existing engine's 16 kHz mono PCM16. SIP handles the local call setup and teardown; RTP carries its narrowband media.

Setup:

```sh
source .venv/bin/activate
export PYTHONPATH=src
VR_SIP_WAV=datasets/voice-en/1.0.0/audio/order-status.wav
```

#### Step 41 — Codec and RTP round-trip

```sh
python -m voiceresolve.telephony codec-roundtrip "$VR_SIP_WAV" /tmp/vr-pcmu.wav --codec PCMU
python -m voiceresolve.telephony codec-roundtrip "$VR_SIP_WAV" /tmp/vr-pcma.wav --codec PCMA
python -m voiceresolve inspect /tmp/vr-pcmu.wav
```

Expect 8 kHz mono PCM WAV, 20 ms RTP packet duration, matching sent/received packet counts, and zero missing, late or invalid packets. The final 20 ms packet may be padded with silence. The regression suite checks known G.711 codewords, RTP header extensions and padding, sequence/timestamp wraparound, duplicate/late packets, invalid payload/SSRC handling and bounded loss concealment.

#### Step 42 — Inbound SIP dispatch

The allowlisted destinations in `config/telephony/inbound-routes.json` are:

| Local SIP extension | Tenant |
|---|---|
| 7001 | commerce |
| 7002 | fintech |

Run an end-to-end local call with synthetic providers and actual SIP/RTP and Silero VAD:

```sh
python -m voiceresolve.telephony simulate "$VR_SIP_WAV" /tmp/vr-sip-reply.wav --dial 7001 --codec PCMU --providers fake
```

Expect `status=completed`, SIP statuses 100/200/200 (INVITE provisional/final and BYE final), a nonempty reply WAV, `call.dispatched` tenant commerce, and `call.ended` reason `remote_bye` with one completed turn. The fake profile returns a fixture transcript and synthesized tone for repeatable wiring checks.

To exercise actual local Whisper, Ollama and platform TTS:

```sh
python -m voiceresolve.telephony simulate "$VR_SIP_WAV" /tmp/vr-sip-local-reply.wav --dial 7002 --codec PCMA --providers local
python -m voiceresolve play /tmp/vr-sip-local-reply.wav
```

The real-provider run uses the generic unauthenticated support prompt. Dispatch assigns the tenant from the dialed destination and creates an isolated voice session. The SIP From header provides no customer authentication, and this route has no privileged business tools.

Unmapped extensions are rejected with SIP 404:

```sh
python -m voiceresolve.telephony simulate "$VR_SIP_WAV" /tmp/vr-sip-unmapped.wav --dial 9999
```

The development gateway supports only loopback UDP, one bidirectional RTP/AVP audio stream with fixed 20 ms G.711 packets, INVITE, ACK, BYE, pending CANCEL and OPTIONS, bounded ingress, and sequential receive/respond turns. It is a controlled test transport; LiveKit SIP bridge/carrier provisioning and public SIP authentication remain future real telephone integration work.

To test separate listener and caller processes, start the listener in one terminal:

```sh
python -m voiceresolve.telephony serve --port 5060 --providers fake
```

In a second terminal, with the same virtual environment and source path:

```sh
python -m voiceresolve.telephony probe datasets/voice-en/1.0.0/audio/order-status.wav /tmp/vr-sip-separate.wav --port 5060 --dial 7001
```

Stop the listener with Ctrl-C. Its lifecycle and stage logs contain generated tenant/session/turn identifiers and timing, and omit SIP caller identifiers and transcripts. The probe writes only the explicitly requested local reply WAV.

Run the focused and full regressions:

```sh
python -m pytest -q tests/test_telephony.py
python -m pytest -q
npm test --prefix web
```

### Steps 43–44 developer acceptance

Migrate the existing local business database to schema v5. The local SIP simulator remains zero-carrier-cost; authenticated outbound execution now records the approving principal, stable request ID, destination, provider mode, duration limit and lifecycle in PostgreSQL.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
VR_SIP_WAV=datasets/voice-en/1.0.0/audio/order-status.wav
VR_REQ="step43-$(date +%s)"
```

#### Step 43 — Authorized outbound call and lifecycle

```sh
python -m voiceresolve.telephony outbound "$VR_SIP_WAV" /tmp/vr-outbound-reply.wav \
  --tenant commerce --principal agent --dial 7001 --request-id "$VR_REQ" \
  --approve --providers fake | tee /tmp/vr-outbound-call.json
```

Expected `created: true`, `call.status: completed`, SIP responses 100/200/200 and a nonempty fixture reply WAV. Inspect the journal and repeat the original request:

```sh
python -m voiceresolve.telephony outbound-status --tenant commerce --principal agent --request-id "$VR_REQ"

python -m voiceresolve.telephony outbound "$VR_SIP_WAV" /tmp/vr-outbound-reply.wav \
  --tenant commerce --principal agent --dial 7001 --request-id "$VR_REQ" \
  --approve --providers fake
```

The second outbound command returns `created: false`, the same call ID and the same lifecycle events. The command starts no new SIP attempt. A change to the destination, codec, input PCM, provider mode or duration bound for the same request ID returns `outbound_idempotency_conflict`. Customer principals, absent approval and destinations outside the tenant's configured route map are denied before dispatch. `--providers local` uses the installed real voice providers for a new authorized request. `--max-seconds` can tighten the configured call duration.

For a running call, invoke the following in a second terminal with the same environment and active staff identity:

```sh
python -m voiceresolve.telephony outbound-cancel --tenant commerce --principal agent --request-id "$VR_REQ"
```

An active call moves to `cancel_requested`; its running local worker tears down signaling and media, then records `cancelled`. A completed call is immutable and returns `applied: false`. An interrupted process may leave an uncertain dialing/answered/cancel-requested record; a duplicate command does not re-dial it. An authenticated provider event can reconcile its lifecycle.

Staff principals can inspect their own calls; tenant administrators can inspect other staff calls in the same tenant using the call ID. The business HTTP API also exposes authenticated GET `/v1/tenants/{tenant_id}/telephony/calls/{call_id}` and POST `/v1/tenants/{tenant_id}/telephony/calls/{call_id}/cancel`.

#### Step 44 — Signed webhook authentication and deduplication

Create the private local secret file once:

```sh
python -m voiceresolve.telephony webhook-keygen --tenant commerce --tenant fintech
```

It creates `output/telephony/webhook-keys.json` with mode 0600 and prints only the path, key ID and tenants. Reuse the existing file on subsequent tests. The development webhook endpoint implements the local SIP-provider HMAC-SHA256 protocol, signing the raw JSON body together with the tenant, key ID and Unix timestamp. Its maximum accepted skew is 300 seconds, and the event is rejected before database changes if the signature or timestamp is invalid. The signing keys are unrelated to the business bearer credentials.

Start the HTTP API in another terminal with the virtual environment, source path and database DSN configured:

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business serve --port 8000 --webhook-keys output/telephony/webhook-keys.json
```

In the original terminal, extract the call ID and send a signed provider event twice:

```sh
VR_CALL_ID=$(python -c 'import json; print(json.load(open("/tmp/vr-outbound-call.json"))["call"]["call_id"])')
VR_EVENT="step44-$(date +%s)"

python -m voiceresolve.telephony webhook-send --tenant commerce --call-id "$VR_CALL_ID" --event-id "$VR_EVENT" --status completed

python -m voiceresolve.telephony webhook-send --tenant commerce --call-id "$VR_CALL_ID" --event-id "$VR_EVENT" --status completed
```

The first fresh authentic event returns HTTP 200 with `duplicate: false`; because the local call already completed, its terminal state is preserved (`applied: false`, `disposition: ignored`). The repeated event returns HTTP 200 with `duplicate: true`. An authorized event for an active call can advance its state once.

Test tampering and a stale delivery (both commands deliberately exit nonzero):

```sh
python -m voiceresolve.telephony webhook-send --tenant commerce --call-id "$VR_CALL_ID" --event-id "${VR_EVENT}-tamper" --status completed --tamper

python -m voiceresolve.telephony webhook-send --tenant commerce --call-id "$VR_CALL_ID" --event-id "${VR_EVENT}-stale" --status completed --timestamp 1
```

Expect HTTP 401 `webhook_unauthorized` and `webhook_stale`. Reuse the original event ID with a different status to see HTTP 409 `webhook_event_conflict`. The local signed-event protocol has durable tenant/event deduplication, atomic journal updates and monotonic terminal-state handling. Carrier-specific signature protocols and live PSTN provisioning are future adapter work.

Run regressions:

```sh
python -m pytest -q tests/test_telephony_outbound.py
python -m pytest -q
npm test --prefix web
```

### Steps 45–46 developer acceptance

The optional Celery job system uses PostgreSQL as the durable job, lifecycle and transactional outbox store. Its default development broker is Kombu's private filesystem transport, which requires no running Valkey service. A loopback Valkey/Redis broker can be selected with `VOICE_JOB_BROKER_URL=redis://127.0.0.1:6379/0`. The filesystem broker was used for the real worker acceptance. The queue message carries only the tenant and job UUID; retries and completion are recorded in PostgreSQL.

Setup from the project root:

```sh
source .venv/bin/activate
export PYTHONPATH=src
python -m pip install -e '.[business,jobs]'
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
```

#### Step 45 — Celery worker, durable jobs and bounded backoff

Start the tenant-bound Celery worker in a separate terminal:

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.jobs worker --tenant commerce \
  --callback-wav datasets/voice-en/1.0.0/audio/order-status.wav --providers fake
```

Start the outbox relay in another terminal:

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.jobs dispatch --tenant commerce --watch
```

Use the original terminal to queue a deterministic retry fixture:

```sh
VR_JOB="step45-$(date +%s)"
python -m voiceresolve.jobs enqueue-fixture --tenant commerce --principal agent --request-id "$VR_JOB" --fail-first 2
sleep 10
python -m voiceresolve.jobs status --tenant commerce --principal agent --request-id "$VR_JOB"
```

Expected lifecycle: `queued → running → retry_wait → running → retry_wait → running → succeeded`, with three attempts and backoff of 2 and 4 seconds. A fixture with `--fail-first 3` exhausts the job's three attempts and records `failed`. Repeating the original enqueue command returns the existing job UUID; changing its payload for the same request ID returns `job_idempotency_conflict`.

Stop/restart the worker or relay to exercise durable queue recovery. The dispatcher commits a timed delivery reservation before publishing, republishes eligible jobs after the visibility interval, and backs off on broker failures. A worker holds a 90-second fenced claim lease. After expiration, another delivery can recover the job within its attempt cap. Duplicate messages and stale claim tokens cannot perform a second state transition. Use `dispatch --tenant commerce` without `--watch` to publish one batch manually.

#### Step 46 — Eligible missed-call callback

Keep the worker and relay running. Use the existing private webhook key file from Step 44; if it has not been created, run:

```sh
python -m voiceresolve.telephony webhook-keygen --tenant commerce --tenant fintech
```

Start the authenticated webhook API in a separate terminal:

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business serve --port 8000 --webhook-keys output/telephony/webhook-keys.json
```

Record explicit **synthetic test-destination consent** as a tenant administrator:

```sh
python -m voiceresolve.jobs callback-consent --tenant commerce --principal admin --dial 7001 --grant
```

Send a signed synthetic missed-call notification. Preserve the variables to repeat the identical event:

```sh
VR_MISSED=$(python -c 'import uuid; print(uuid.uuid4())')
VR_EVENT="step46-$(date +%s)"
VR_OCCURRED=$(date +%s)

python -m voiceresolve.telephony webhook-send-missed \
  --tenant commerce --inbound-call-id "$VR_MISSED" \
  --event-id "$VR_EVENT" --dial 7001 --reason no_answer \
  --occurred-at "$VR_OCCURRED" --verified-destination \
  | tee /tmp/vr-missed-call.json
```

The response should contain `eligibility: eligible` and a new job UUID. Repeat the exact command with the same IDs; expect `duplicate: true` and the same job. The worker processes it over the existing authorized local SIP outbound path using the tenant agent's private credential:

```sh
VR_CALLBACK_JOB=$(python -c 'import json; print(json.load(open("/tmp/vr-missed-call.json"))["result"]["job_id"])')
python -m voiceresolve.jobs status --tenant commerce --principal admin --job-id "$VR_CALLBACK_JOB"
```

Expected `status: succeeded` with one completed outbound call ID in `result`. The fixture worker uses the supplied existing synthetic WAV. For a local greeting with real providers, render an explicit synthetic greeting WAV using `python -m voiceresolve synthesize "Hello, this is VoiceResolve returning your support call." output/telephony/callback-greeting.wav`, then start the worker with `--callback-wav output/telephony/callback-greeting.wav --providers local`.

Eligibility requires the signed provider's verified local destination, the tenant-owned route, an active recorded consent, an enabled tenant, occurrence within 30 minutes, and no eligible callback for that destination in the previous five minutes. The job and consent are rechecked in the outbound admission transaction. The same missed-call UUID cannot enqueue another job even if a new delivery event ID is used. An unverified SIP From header is insufficient to schedule a callback.

Revoke the demo consent when finished:

```sh
python -m voiceresolve.jobs callback-consent --tenant commerce --principal admin --dial 7001 --revoke
```

A fresh signed missed call after revocation returns `eligibility: consent_required`. A previously queued callback is skipped if consent was revoked before its outbound admission. A crash after an admitted call is recovered by reconciling the original stable call request; terminal failure or an unresolved outcome never automatically creates a second outbound call.

Run regressions:

```sh
python -m pytest -q tests/test_jobs_callbacks.py
python -m pytest -q
npm test --prefix web
```

Stop the API, worker and relay with Ctrl-C. These steps use synthetic loopback calls and the local provider signature protocol. External PSTN remains disabled.

### Steps 47–48 developer acceptance

Migrate the existing database to schema v7. Authorized local outbound calls support a controlled human-support queue and explicit synthetic recording consent. Calls without consent have no stored call recording. The public, unverified loopback SIP listener uses a truthful human-support fallback and does not create a privileged staff queue or record caller media.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
VR_REQ="step47-48-$(date +%s)"
```

#### Step 47 — Human handoff and transfer summary

Run the existing synthetic human-support utterance through actual local speech providers. For this combined Steps 47–48 test, `--recording-consent` explicitly attests to consent for the synthetic local call recording; omit it to test the handoff alone.

```sh
python -m voiceresolve.telephony outbound \
  datasets/voice-en/1.0.0/audio/human-support.wav /tmp/vr-handoff-reply.wav \
  --tenant commerce --principal agent --dial 7001 --request-id "$VR_REQ" \
  --approve --providers local --recording-consent --retention-days 1 \
  | tee /tmp/vr-call-services.json
```

Expect a completed local call, a `handoff.status` of `queued`, and an available recording if consent was supplied. The voice responder recognizes the explicit human request before normal LLM generation, creates one durable queue entry, speaks the controlled fallback and stops automated follow-up for that dialog. The structured transfer summary contains issue category, language, bounded turn count, unresolved status, identity-verification status and the staff next action. It excludes the caller's raw transcript and contact identifiers. An unavailable live agent connection is explicitly communicated; the queue is a local staff follow-up task.

```sh
VR_HANDOFF=$(python -c 'import json; print(json.load(open("/tmp/vr-call-services.json"))["call"]["handoff"]["handoff_id"])')
VR_CALL_ID=$(python -c 'import json; print(json.load(open("/tmp/vr-call-services.json"))["call"]["call_id"])')

python -m voiceresolve.telephony handoff-list --tenant commerce --principal admin --status queued
python -m voiceresolve.telephony handoff-accept --tenant commerce --principal admin --handoff-id "$VR_HANDOFF"
python -m voiceresolve.telephony handoff-resolve --tenant commerce --principal admin --handoff-id "$VR_HANDOFF"
```

Expect `queued → accepted → resolved`. An already claimed handoff cannot be claimed by a different staff member. Staff may review their tenant's sanitized queue; only the assignee or tenant administrator can resolve an accepted entry. Other tenants and customer principals are denied.

#### Step 48 — Recording consent, private access, expiration and playback

A consented authorized local call captures actual decoded narrowband RTP media to a bounded in-memory stereo PCM16 buffer (8 kHz; caller left, assistant right) on a shared local media timeline. The private final PCM object and metadata are stored in PostgreSQL under call-owner/tenant-admin RLS. The consent and requested retention are part of the approved call request's idempotency fingerprint, preventing retrospective consent through a repeated outbound command. The recording appears only when actual media was captured and consent is still active at commit.

Inspect and export the recording created in the preceding test:

```sh
python -m voiceresolve.telephony recording-status --tenant commerce --principal agent --call-id "$VR_CALL_ID"

python -m voiceresolve.telephony recording-play \
  --tenant commerce --principal agent --call-id "$VR_CALL_ID" \
  --output "/tmp/vr-recording-$VR_REQ.wav"

python -m voiceresolve play "/tmp/vr-recording-$VR_REQ.wav"
```

The recording reports `state: available`, `playable: true`, 8000 Hz and two channels. The explicitly requested local export is created with mode 0600 and cannot overwrite an existing file. Alternatively omit `--output` to play directly. The API offers authenticated metadata and WAV access at `/v1/tenants/{tenant_id}/telephony/calls/{call_id}/recording` and `/recording/audio`, respectively. Audio responses have private, no-store caching headers. Access is journaled.

Revocation clears the stored PCM and prevents subsequent playback for this consented call:

```sh
python -m voiceresolve.telephony recording-revoke --tenant commerce --principal agent --call-id "$VR_CALL_ID"
python -m voiceresolve.telephony recording-status --tenant commerce --principal agent --call-id "$VR_CALL_ID"
```

Expected `state: revoked` and `playable: false`. A repeat playback is rejected with `recording_unavailable`. Revocation during a call also discards the capture buffer and prevents final storage.

The retention period defaults to seven days (range 1–30), beginning at consent. At the deadline, playback is denied even if cleanup has not yet run. Run the following as a tenant administrator periodically to remove expired PCM while keeping the metadata and audit history:

```sh
python -m voiceresolve.telephony recording-purge --tenant commerce --principal admin
```

The purge command only removes expired recordings. Locally exported copies are controlled by the operator and remain outside server-side retention.

#### Tests

```sh
python -m pytest -q tests/test_telephony_call_services.py
python -m pytest -q
npm test --prefix web
```

The SIP handoff is a controlled follow-up queue in the local simulator. External PSTN, live human-agent bridging and real caller consent collection require provisioned adapters; the recording consent option is solely for explicitly consented synthetic local tests.

### Steps 49–51 developer acceptance

Apply schema v8 to the existing local database. Stop and restart the previous Celery worker and relay before running the new notification job type; old worker processes still have the earlier task implementation loaded. The local-only profile continues to keep PSTN and real WhatsApp delivery disabled.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
```

#### Step 49 — WhatsApp ticket confirmation and follow-up

The local simulator uses a tenant/customer-bound synthetic recipient alias (such as `demo-commerce-001`), explicit recorded consent and an approved fixed template. It does not contact a real WhatsApp provider. A staff member queues a message against an existing authorized support ticket; the worker rechecks consent, the ticket status for follow-ups, and the operation policy before recording simulated delivery.

Start a **fresh** tenant worker and dispatcher in separate terminals after activating the same environment and database DSN:

```sh
python -m voiceresolve.jobs worker --tenant commerce \
  --callback-wav datasets/voice-en/1.0.0/audio/order-status.wav --providers fake
```

```sh
python -m voiceresolve.jobs dispatch --tenant commerce --watch
```

Create a synthetic ticket and grant test-recipient consent in the original terminal:

```sh
VR_TICKET_REQ="step49-$(date +%s)"
python -m voiceresolve.business workflow --tenant commerce --principal customer-1 \
  --allow-ticket-create --request-id "$VR_TICKET_REQ" "Create a support ticket for a damaged parcel" \
  | tee /tmp/vr-step49-ticket.json

VR_TICKET=$(python -c 'import json; print(json.load(open("/tmp/vr-step49-ticket.json"))["record"]["ticket_id"])')
python -m voiceresolve.telephony whatsapp-consent --tenant commerce --principal admin \
  --customer CUST-001 --recipient demo-commerce-001 --grant
```

Queue a confirmation and inspect its job:

```sh
VR_CONFIRM="step49-confirm-$(date +%s)"
python -m voiceresolve.telephony whatsapp-queue --tenant commerce --principal agent \
  --ticket-id "$VR_TICKET" --template ticket_confirmation --request-id "$VR_CONFIRM" --approve

python -m voiceresolve.telephony whatsapp-status --tenant commerce --principal agent --request-id "$VR_CONFIRM"
```

Expect `status: simulated_delivered`, `job_status: succeeded` and zero external cost when the worker finishes. Repeat the queue command using the same request ID; it returns the existing notification/job, without a second delivery. A second confirmation request for the same ticket also reuses its matching confirmation. Use a separate approved request for a follow-up:

```sh
VR_FOLLOW="step49-follow-$(date +%s)"
python -m voiceresolve.telephony whatsapp-queue --tenant commerce --principal agent \
  --ticket-id "$VR_TICKET" --template ticket_followup --request-id "$VR_FOLLOW" --approve
python -m voiceresolve.telephony whatsapp-status --tenant commerce --principal agent --request-id "$VR_FOLLOW"
```

Revoke the synthetic consent when finished:

```sh
python -m voiceresolve.telephony whatsapp-consent --tenant commerce --principal admin \
  --customer CUST-001 --recipient demo-commerce-001 --revoke
```

New requests lacking consent fail before enqueue. Consent withdrawn before delivery or a follow-up whose ticket status changed results in a skipped message. An exhausted delivery job marks its pending notification failed, allowing a fresh explicit request; a committed simulated delivery is reconciled instead of resent. The authenticated business API also exposes consent, queue and status routes under `/v1/tenants/{tenant_id}/whatsapp`.

#### Step 50 — Telephony and failure integration regression suite

```sh
python -m pytest -q tests/test_telephony.py tests/test_telephony_outbound.py \
  tests/test_jobs_callbacks.py tests/test_telephony_call_services.py tests/test_phase5_operations.py
```

The integration suite covers UDP SIP/RTP negotiation, loss and lifecycle cleanup, actual provider failure and timeout, consent revocation, atomic quota reservation, webhook replay, callback and notification interruption recovery, and kill-switch suppression of queued operations. The full regression suite also preserves the previous voice, business and evaluation functionality.

#### Step 51 — Billable operation approval, daily limits and kill switch

Inspect the tenant operation policy and UTC-day counts:

```sh
python -m voiceresolve.telephony operation-policy --tenant commerce --principal admin
```

The initial local caps are 50 calls and 50 simulated messages per UTC day per tenant. Each committed local call admission or simulated delivery reserves one slot atomically. Repeated requests do not increment the reservation count. A tenant administrator can set `--call-limit N` or `--message-limit N` (including zero); an exceeded limit returns `operation_limit_reached`. Counts include admitted attempts that fail or are cancelled.

A hypothetical external operation quote requires exact destination, channel, duration and supplied cost estimate, with a five-minute expiry. The estimate is a review input, not a carrier price. The administrator approves the exact fingerprint:

```sh
python -m voiceresolve.telephony billable-plan --tenant commerce --principal agent \
  --channel pstn --destination demo-7001 --max-seconds 30 --estimate-usd 0.01 \
  | tee /tmp/vr-billable-quote.json
VR_QUOTE=$(python -c 'import json; print(json.load(open("/tmp/vr-billable-quote.json"))["quote_id"])')
VR_FINGERPRINT=$(python -c 'import json; print(json.load(open("/tmp/vr-billable-quote.json"))["fingerprint"])')

python -m voiceresolve.telephony billable-approve --tenant commerce --principal admin \
  --quote-id "$VR_QUOTE" --fingerprint "$VR_FINGERPRINT"

python -m voiceresolve.telephony billable-check --tenant commerce --principal agent --quote-id "$VR_QUOTE"
```

Expect an approved quote followed by `external_operations_disabled`. An unapproved, modified or expired quote cannot pass admission either. No carrier credentials, external billable adapters or positive external budget have been enabled. Approval does not override the local-only policy or the tenant kill switch.

After completing other demo work, demonstrate the tenant kill switch:

```sh
python -m voiceresolve.telephony operation-policy --tenant commerce --principal admin --disable
python -m voiceresolve.telephony outbound datasets/voice-en/1.0.0/audio/order-status.wav /tmp/vr-blocked-call.wav \
  --tenant commerce --principal agent --dial 7001 --request-id "step51-$(date +%s)" --approve
python -m voiceresolve.telephony operation-policy --tenant commerce --principal admin --enable
```

Expect `operation_disabled` on the middle command. The same persistent switch suppresses new simulated notifications and missed-call callback admissions, including queued operations at dispatch. A fully admitted in-flight local operation may finish; the admission transaction establishes the boundary. The new policy applies across worker processes. Existing call and message records remain inspectable. The equivalent authenticated operation-policy and billable quote/decision/check HTTP endpoints are under `/v1/tenants/{tenant_id}/telephony`.

Full acceptance:

```sh
python -m pytest -q tests/test_phase5_operations.py
python -m pytest -q
npm test --prefix web
```

Phase 5 interview preparation: [42 interview questions](output/pdf/VoiceResolve_Phase_5_Interview_Questions.pdf).

## Steps 52–53 developer acceptance

Phase 6 uses the bare React Native 0.81.5 client in `mobile/`, with native Android and iOS source projects and React Native Community CLI tooling. Sign-in verifies an existing opaque tenant access token using the restricted business database. React Navigation exposes the authenticated home and call screens. The opt-in mobile API runs in the existing loopback LiveKit gateway. Each call receives a fresh tenant-scoped room and a microphone-only participant JWT that expires after 120 seconds. The native SDK uses the same continuous `utterance-stream` microphone contract and subscribes to the worker's audio. Credentials remain in app memory for the signed-in session.

### 1. Install and run automated checks

Use Node 22.18 or newer for the mobile tests. Run the checks from the repository root.

```sh
nvm use 22
source .venv/bin/activate
export PYTHONPATH=src
npm ci --prefix web
npm ci --prefix mobile
python -m pytest -q
npm test --prefix web
npm test --prefix mobile
npm run typecheck --prefix mobile
```

Expect 301 Python, 3 browser and 10 mobile tests. Verify Metro can bundle the Android project.

```sh
npm run bundle:android --prefix mobile -- \
  --bundle-output /tmp/vr-mobile-android.bundle \
  --assets-dest /tmp/vr-mobile-android-assets
```

The bare ARM64 debug APK compiled successfully on this Mac. The generated APK is at `mobile/android/app/build/outputs/apk/debug/app-debug.apk`. For a repeatable local native build on Apple Silicon, use `cd mobile/android && ./gradlew :app:assembleDebug -PreactNativeArchitectures=arm64-v8a` with the local Android SDK configured.

The bare app uses the native LiveKit WebRTC libraries. Use Android Studio's Device Manager to create and boot an emulator, or attach a device with debugging enabled. [LiveKit React Native setup](https://docs.livekit.io/transport/sdk-platforms/react-native/), [React Native environment setup](https://reactnative.dev/docs/set-up-your-environment).

### 2. Start the shared services

Keep LiveKit running in Terminal 1.

```sh
livekit-server --dev --config config/livekit.local.yaml
```

Terminal 2, from the repository root. Ensure the local Ollama server is running with the configured model; use your existing working Whisper device configuration.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
if [ ! -f output/business/demo-access.json ]; then
  python -m voiceresolve.business seed-demo
fi
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-web --mobile --port 8765
```

The existing browser endpoint remains accessible on this gateway. The mobile API is enabled only when `--mobile` is supplied. Its versioned routes require the business tenant bearer on each request. The gateway still listens exclusively on 127.0.0.1.

While both services are running, the following optional headless acceptance probe exercises the issued-token call and saves the returned speech for listening on the Mac. It uses the same microphone track name as the app and releases the room after receiving a reply.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python scripts/mobile_voice_smoke.py --output /tmp/vr-mobile-reply.wav
afplay /tmp/vr-mobile-reply.wav
```

Expect the authenticated tenant/principal, a generated session ID, positive `reply_audio_seconds` and `state` equal to `ended`.

### 3. Forward ports and launch the Android app

In Terminal 3, use the repository root with one emulator or device connected.

```sh
nvm use 22
adb devices -l
adb reverse tcp:8765 tcp:8765
adb reverse tcp:7880 tcp:7880
adb reverse tcp:7881 tcp:7881
adb reverse tcp:8081 tcp:8081
npm start --prefix mobile
```

In a separate terminal from the repository root, build and install the app for the connected device.

```sh
nvm use 22
export ANDROID_HOME="$HOME/Library/Android/sdk"
npm run android --prefix mobile -- --active-arch-only --no-packager
```

ADB reverse preserves the local-only profile on Android. Port 8765 is the authenticated API, 7880 is LiveKit signaling, 7881 is LiveKit ICE/TCP media fallback and 8081 is Metro. UDP is unavailable through ADB reverse. Leave the forwards in place throughout the call. On the iOS simulator, localhost is shared with the Mac. The iOS Metro bundle and native project configuration were checked. To build and launch the native iOS app, install full Xcode and the Ruby/CocoaPods prerequisites, then install native dependencies and run the iOS app.

```sh
cd mobile
bundle install
cd ios
bundle exec pod install
cd ..
npm run ios
```

For an already installed Android build, keep Metro running with `npm start --prefix mobile` and open VoiceResolve on the device.

### 4. Sign in and test a call

In Terminal 4, retrieve the existing demo principal's token into the Mac clipboard and verify its API audience from the repository root.

```sh
source .venv/bin/activate
VR_COMMERCE_TOKEN=$(python -c 'import json; print(next(c["token"] for c in json.load(open("output/business/demo-access.json"))["credentials"] if c["tenant_id"]=="commerce" and c["principal_id"]=="customer-1"))')
printf '%s' "$VR_COMMERCE_TOKEN" | pbcopy
curl -fsS -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8765/v1/tenants/commerce/me
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $VR_COMMERCE_TOKEN" http://127.0.0.1:8765/v1/tenants/fintech/me
```

Expect `commerce`, `customer-1`, `customer` and `CUST-001` from the first request, then HTTP 401 from the second.

1. Open VoiceResolve, enter tenant `commerce`, paste the token and sign in. Verify the home screen displays the authenticated principal and role.
2. Tap **General voice call**, grant microphone permission and wait for **Listening**. Say “I want to check my refund status” and listen to the local agent's reply.
3. Tap **Mute microphone** and check the muted indication. Unmute, speak again and verify the worker responds. Use headphones for microphone/speaker checks.
4. Tap **End call** and return to the home screen. Verify the call ends and a subsequent call creates a fresh session. Sign out to return to the sign-in screen.
5. Deny microphone permission in device settings or after reinstalling the test app. Verify the call shows a permission error. Restore permission and retry. Verify an incorrect tenant/token combination cannot sign in.

The general voice call uses the existing local prompt and conversation engine. The [Steps 54–55 developer acceptance](#steps-5455-developer-acceptance) adds business support, transcripts and history. The server smoke joined the actual issued-token LiveKit room, published a synthetic persistent microphone stream, received 7.06 seconds of real synthesized reply audio and deleted the room after disconnect. Device microphone, playback and Android ICE/TCP routing must be checked on a connected development device/emulator.

## Steps 54–55 developer acceptance (Android)

The Android home screen offers **Business support call**, **General voice call**, and **Call history**. The business mode uses the existing authenticated specialist workflow for verified order, payment, refund and policy responses. The general mode uses the conversational local voice provider. Both modes show tentative/final user transcripts and completed agent replies. Completed calls save tenant/principal-scoped text and a resolution summary in PostgreSQL schema v9. Summaries distinguish verified business answers, generic answers, interrupted or incomplete turns, and follow-up needed.

### 1. Regression checks

```sh
nvm use 22
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q
npm test --prefix web
npm test --prefix mobile
npm run typecheck --prefix mobile
```

Expect 302 Python, 3 browser and 19 mobile tests. The Android bundle and ARM64 debug APK can be built using these commands from the repository root.

```sh
npm run bundle:android --prefix mobile -- \
  --bundle-output /tmp/vr54-android.bundle \
  --assets-dest /tmp/vr54-android-assets
cd mobile/android
./gradlew :app:assembleDebug -PreactNativeArchitectures=arm64-v8a
cd ../..
```

### 2. Migrate and restart the local gateway

Keep the current local LiveKit server and Ollama running. Stop the previous `live-web` process in its terminal (Ctrl+C), then run the following from the repository root in that terminal. The new mobile client checks the gateway's selected call mode before joining.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-web --mobile --port 8765
```

Expect schema version 9 and enforced row-level security. Completed mobile history is stored in the owner-scoped `mobile_voice_history` table. The active transcript snapshot is available only to the authenticated session owner, and archived calls remain accessible across gateway restarts.

### 3. Headless voice and interruption acceptance

Open a separate terminal from the repository root while LiveKit and the updated gateway are running.

```sh
source .venv/bin/activate
export PYTHONPATH=src
python scripts/mobile_voice_smoke.py --mode business \
  --wav datasets/voice-en/1.0.0/audio/order-reference.wav \
  --output /tmp/vr54-order-reply.wav
afplay /tmp/vr54-order-reply.wav
```

Expect `history_saved: true`, `outcome: verified_answer`, `reference: VR-4812`, and `record_status: shipped`. The probe checks that the saved call appears in the authenticated history list.

```sh
python scripts/mobile_voice_smoke.py \
  --interrupt datasets/voice-en/1.0.0/audio/change-address.wav \
  --output /tmp/vr55-interrupt-reply.wav
afplay /tmp/vr55-interrupt-reply.wav
```

Expect one interrupted turn, a completed replacement response, an ended session and a saved call. The second synthetic utterance enters the same persistent microphone stream during the first reply.

### 4. Android device acceptance

Keep Metro running in a separate terminal (`nvm use 22` and `npm start --prefix mobile`). With the phone connected and unlocked, run from the repository root.

```sh
nvm use 22
adb devices -l
adb reverse tcp:8081 tcp:8081
adb reverse tcp:8765 tcp:8765
adb reverse tcp:7880 tcp:7880
adb reverse tcp:7881 tcp:7881
npm run android --prefix mobile -- --active-arch-only --no-packager
```

Sign in as `commerce/customer-1`. For a physical Android phone, focus and clear the Access token field, then send the existing demo token directly to that field using ADB.

```sh
.venv/bin/python -c 'import json; print(next(c["token"] for c in json.load(open("output/business/demo-access.json"))["credentials"] if c["tenant_id"]=="commerce" and c["principal_id"]=="customer-1"))' | adb shell 'IFS= read -r token; input text "$token"'
```

1. Tap **Business support call**. Ask “What is the status of my order VR-4812?” Verify the user transcript, the spoken and displayed shipped status, and the **Verified VR-4812 · shipped** evidence label. Ask for refund `VR-REF-9001` and expect `pending`.
2. End the call. The summary should report the verified response and completed turns. Return home, open **Call history**, select the call and verify its saved transcript and summary. Sign out and back in to confirm owner-scoped history remains available.
3. In **General voice call**, interrupt the agent mid-reply. Verify the old response is marked interrupted and the replacement response remains visible and audible. Try muting and unmuting while connected.
4. While the microphone is muted, simulate a short API connection outage from a separate terminal: `adb reverse --remove tcp:8765`. Restore it after a few seconds with `adb reverse tcp:8765 tcp:8765`. The transcript status should show retrying and recover on the same call. A separate LiveKit signaling/media interruption with a short USB disconnect can exercise the SDK reconnect path. Reattach and restore all four `adb reverse` mappings promptly. The same room resumes if available and the prior mute choice is restored. If the room disconnects or the 20-second recovery window expires, the app ends the call and allows a fresh one.
5. During a muted call, send the app to the background using Android Home, then reopen it. Verify that the foreground-only call ended, the microphone and audio session closed, and the call history remains available. Test an explicit disconnect and denied microphone permission as well.

The server stores completed text transcripts and deterministic summaries, with interrupted tentative text omitted. Resolution labels describe the actual response outcome and identify unfinished requests for follow-up. Business mode uses authenticated read/confirmation workflows with existing financial-action denial rules.

## Steps 56–57 developer acceptance

The `dashboard/` Next.js App Router project provides tenant administrator sign-in, a live overview, current Android voice and local outbound SIP call status, consented SIP recording playback, and business/local-operation configuration. The browser uses an opaque HttpOnly session cookie with an eight-hour lifetime. The Next.js server keeps the administrator bearer in memory, rechecks the identity for each protected request, and uses the existing loopback Python APIs. The dashboard presents local capabilities and the existing local policy gates.

### 1. Regression checks and build

Run these from the repository root.

```sh
nvm use 22
source .venv/bin/activate
export PYTHONPATH=src
npm ci --prefix dashboard
python -m pytest -q
npm test --prefix web
npm test --prefix mobile
npm test --prefix dashboard
npm run typecheck --prefix dashboard
npm run build --prefix dashboard
```

Expect 305 Python, 3 browser-state, 19 mobile and 4 dashboard tests. The Next.js production build should complete.

### 2. Start the Python services

Apply the additive schema v10 migration for tenant-admin feature updates. Start the database and check the restricted role.

```sh
source .venv/bin/activate
export PYTHONPATH=src
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check
```

Keep LiveKit running in Terminal 1.

```sh
livekit-server --dev --config config/livekit.local.yaml
```

In Terminal 2, restart the voice gateway to enable the new administrator live-session endpoint.

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
python -m voiceresolve live-web --mobile --port 8765
```

In Terminal 3, start or restart the business API.

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business serve --port 8000
```

### 3. Launch and authenticate the dashboard

In Terminal 4, run the local Next.js server from the repository root.

```sh
nvm use 22
npm run dev --prefix dashboard
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000). The production-build alternative is `npm run start --prefix dashboard` after the build. The default server-side backend origins are `http://127.0.0.1:8000` and `http://127.0.0.1:8765`. If these services use alternate ports, set `VOICE_ADMIN_BUSINESS_URL` and `VOICE_ADMIN_VOICE_URL` in the Next.js server's environment. Both accept explicit loopback HTTP origins.

Copy the demo `commerce/admin` token to the Mac clipboard from the repository root.

```sh
.venv/bin/python -c 'import json; print(next(c["token"] for c in json.load(open("output/business/demo-access.json"))["credentials"] if c["tenant_id"]=="commerce" and c["principal_id"]=="admin"))' | pbcopy
```

Enter tenant `commerce`, paste the administrator token and sign in. The customer and support-agent demo tokens should be rejected on this administrator dashboard. A valid token supplied for a different tenant should also be rejected.

### 4. Verify the dashboard views

1. Open **Live calls** and start a business or general call from Android using the existing mobile client. The new tenant-owned room should appear within the dashboard's five-second refresh cycle. End the call to observe its transition to recently ended status. Live mobile call metadata comes from the running voice gateway; completed SIP calls are shown from PostgreSQL.
2. Open **Recordings** to view consent, duration, retention and availability. Play an available consented recording. Playback revalidates the recording's tenant ownership, state and retention at the existing Python audio endpoint. Expired or revoked recordings show unavailable playback.
3. Open **Configuration**. Toggle order lookup off, save the business settings, then refresh and verify the setting is persisted. Restore the original setting after the check. The local operation switch and call/message quotas use the existing tenant operation-policy API.
4. Sign out and sign in as `fintech/admin` with the matching fintech token. Verify that commerce call IDs and recording entries are absent. Sign out again and verify that the dashboard requires sign-in.

If the demo contains only unavailable recordings, create one consented synthetic local SIP recording from a separate project terminal.

```sh
source .venv/bin/activate
export PYTHONPATH=src
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.telephony outbound \
  datasets/voice-en/1.0.0/audio/human-support.wav /tmp/vr-dashboard-reply.wav \
  --tenant commerce --principal agent --dial 7001 \
  --request-id "dashboard-recording-$(date +%s)" \
  --approve --providers local --recording-consent --retention-days 1
```

Refresh the Recordings page and play the resulting entry. This command uses the explicitly consented synthetic local call and the existing local recording store.

### 5. Browser automation

With the dashboard and Python services running, install the matching headless browser and test sign-in, tenant isolation, calls, recordings and configuration.

```sh
cd dashboard
npx playwright install chromium --only-shell
cd ..
npm run test:browser --prefix dashboard
```

The optional `VOICE_ADMIN_SMOKE_WRITE=1` mode exercises a configuration save, reload and restoration of the original order-lookup flag against the selected demo database. The implementation verification ran the production build against an isolated PostgreSQL fixture with a real LiveKit session and a playable synthetic consented SIP recording, including the write-mode check.

## Steps 58–60 developer acceptance

The dashboard streams local investigation progress and verified evidence through the Vercel AI SDK UI protocol. It uses the existing Python specialist workflow for scoped order, refund, payment, customer, ticket, and policy reads. The **Usage & spending** view shows local activity, recorded external spend, and the enforced zero external budget. Administrator opt-in reveals request-only configuration and exact quote review.

### Run the regression suites

From the repository root, activate the existing Python environment and select Node.js 22. The voice acceptance run uses the CPU/INT8 settings required by this checkout.

```sh
nvm use 22
source .venv/bin/activate
python -m pip install -e '.[business,live,dev]'
npm ci --prefix web
npm ci --prefix mobile
npm ci --prefix dashboard
python -m pytest -q
npm test --prefix web
npm test --prefix mobile
npm run typecheck --prefix mobile
npm test --prefix dashboard
npm run typecheck --prefix dashboard
npm run build --prefix dashboard
```

### Run the integrated browser and native-gateway scenarios

Keep Ollama running with `qwen2.5:3b` available. Install the local LiveKit server and PostgreSQL server tools. The voice tests use the repository WAV fixtures, local Whisper and platform TTS. The harness starts isolated test instances and uses an ephemeral vault key and demo credentials.

```sh
npm exec --prefix dashboard -- playwright install chromium
VOICE_STT_DEVICE=cpu VOICE_STT_COMPUTE_TYPE=int8 VR_PHASE6_E2E=1 python -m pytest -q -s tests/test_phase6_e2e.py
```

Expect browser voice connection, interruption, microphone permission, mute and disconnect to pass. The native-gateway probes verify the issued-token WebRTC business call, order `VR-4812` shipped, interruption, and saved owner-scoped history. The dashboard browser checks scoped investigation evidence, live calls, recording playback, configuration, encrypted credential handling and request-only quote approval. Run the [Android device acceptance](#4-android-device-acceptance) for microphone, playback and reconnection on a physical device.

### Verify the dashboard with your local demo

Apply schema 11 before starting the updated backend. Keep a dedicated vault key for this local database. If you already have one, keep using it. The example creates a private file only when absent.

```sh
source .venv/bin/activate
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business migrate
python -m voiceresolve.business check

if [ ! -f output/business/byok-vault.key ]; then
  (umask 077 && set -C && python -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())' > output/business/byok-vault.key)
fi
export VOICE_BYOK_VAULT_KEY="$(cat output/business/byok-vault.key)"
python -m voiceresolve.business serve --port 8000
```

In another terminal, run `nvm use 22` and `npm run dev --prefix dashboard`. Sign in as `commerce/admin` using the [existing demo credential](#3-launch-and-authenticate-the-dashboard). Keep the [local voice gateway](#2-start-the-python-services) running if you want live calls displayed.

1. Open **Investigation**, enter `Check order VR-4812`, and select **Investigate**. Expect the tenant access check, two authenticated order reads, and the verified shipped status.
2. Open **Usage & spending**. Expect a zero external budget and disabled paid dispatch. Expand **Review request-only settings** to see its warnings and configuration. Save a test credential with a monthly cap of `5` and a session cap of `1`. The saved credential is masked. **Validate local vault** checks its encrypted storage without contacting the provider.
3. Prepare a hypothetical PSTN quote for `+15550101234`, `30` seconds, and `0.05` USD. Review the scope, expiry, and estimate, then approve. Expect the approval to be recorded and external spend to remain `$0.00`. Select **Disable request-only setup** to remove the saved credential.

Caps in request-only settings are proposed amounts. The server enforces a zero external budget, and the quote flow cannot place calls or send messages.

## Phase 7 steps 61–62 acceptance

[Phase 6 interview questions (42 prompts)](output/pdf/VoiceResolve_Phase_6_Interview_Questions.pdf)

Run the following from the project root. Docker Desktop or another running Docker Engine with Compose v2.24+ is required for the container check. The stack uses a separate PostgreSQL volume. The local Mac audio engine and LiveKit remain host processes so the existing Apple voices, WebRTC routing and Android USB setup continue to work.

### Start the local services

```bash
source .venv/bin/activate
python -m pip install -e '.[business,live,dev,observability]'
python scripts/compose_setup.py
export VR_LOCAL_UID="$(id -u)"
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 240
docker compose ps -a
python scripts/phase7_smoke.py --grafana
```

The migration job should exit with code 0. The smoke test checks the business API, dashboard, collector, Prometheus, Grafana and Jaeger. It sends one unauthenticated identity request and expects a 401. It checks for that route in Prometheus and prints the matching Jaeger trace URL. Allow up to one minute after startup for the first scrape.

| Local endpoint | What to check |
|---|---|
| [Dashboard](http://127.0.0.1:13000) | Sign in to the Compose tenant database |
| [Business readiness](http://127.0.0.1:18000/readyz) | Restricted PostgreSQL role and enforced row-level security |
| [Dashboard readiness](http://127.0.0.1:13000/readyz) | Backend responds with ready status |
| [Grafana operations](http://127.0.0.1:13001/d/vr-operations) | Service readiness, request volume, errors, latency, voice stages and interruptions |
| [Prometheus targets](http://127.0.0.1:9090/targets) | Collector exporter is up |
| [Jaeger](http://127.0.0.1:16686) | Search by service or paste a trace ID from the JSON logs |

Use the Grafana username `admin`. On macOS, run `pbcopy < output/compose/secrets/grafana` and paste the password at sign-in. Run `docker compose logs --tail=25 business` to find the `trace_id` matching the acceptance request.

### First-time demo access

Run this once on the new Compose database. It creates a private demo credential file in the dedicated volume and copies it to the ignored local directory. Keep that file for subsequent logins.

```bash
docker compose run --rm --no-deps migrate seed
(umask 077 && set -C && docker compose run --rm -T --no-deps --entrypoint cat migrate /demo/access.json > output/compose/access.json)
python -c 'import json; print(next(c["token"] for c in json.load(open("output/compose/access.json"))["credentials"] if c["tenant_id"]=="commerce" and c["principal_id"]=="admin"))' | pbcopy
```

Sign in to the Compose dashboard as `commerce`, paste the admin token, then ask **Investigation** to check order `VR-4812`. The expected status is `shipped`. Existing Mac demo credentials belong to the original database. See the [deployment runbook](RUNBOOK.md#phase-7-steps-6162) for the Android connection, recovery and native monitoring instructions.

### Automated checks and shutdown

```bash
python -m pytest -q tests/test_operations.py
npm test --prefix dashboard
npm run typecheck --prefix dashboard
npm run build --prefix dashboard
docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
docker compose down
```

Keep the data volumes and the files in `output/compose/secrets` together for the next startup. Docker's local log driver retains bounded JSON logs. Jaeger stores recent traces in memory.

## Phase 7 steps 63–64 acceptance

### Quick checks

From the repository root, use the existing local development environment with the business, dev, live and observability extras.

```bash
source .venv/bin/activate
export PYTHONPATH=src
python scripts/voice_load.py --sessions 5
python -m pytest -q tests/test_phase7_calls.py tests/test_phase7_safety.py
```

The controlled exercise should show five simultaneous rooms, five completed calls, one rejection at the limit, one refusal during drain, zero active rooms after draining and a rejected overfull buffer. This fast run uses the gateway's actual reservation logic and PCM buffer with controlled worker and room callbacks. The isolated database tests require the PostgreSQL server utilities on PATH.

### Five real WebRTC calls

Install the local LiveKit server and use the same local Whisper cache and installed Mac TTS voice as the gateway. This test provisions its own demo credentials, restricted PostgreSQL database, gateway and LiveKit instance on temporary loopback ports. It needs no running Docker stack, Node, connected phone or external provider.

```bash
source .venv/bin/activate
VOICE_STT_DEVICE=cpu VOICE_STT_COMPUTE_TYPE=int8 VR_PHASE7_LOAD=1 \
  python -m pytest -q -s tests/test_phase7_load.py
```

The admission limit for the isolated test is five. Six simultaneous authenticated starts must produce five distinct rooms and one HTTP 503 with Retry-After. The test publishes microphone audio to all five rooms in parallel, receives reply audio, checks durable owner history and verifies the administrator cannot read those transcripts. On macOS it opens another session and sends SIGUSR1 to the temporary gateway. Readiness must return 503, liveness 200, and the existing owner must be able to end the active call. The test tears down its own processes. See [measured results](MEASUREMENTS.md#phase-7-steps-6364) for the actual timings.

### Regression checks

```bash
python -m pytest -q
npm test --prefix dashboard
npm test --prefix mobile
npm test --prefix web
npm run typecheck --prefix dashboard
npm run typecheck --prefix mobile
```

The default run skips the two hardware-dependent suites. Run the five-call check above and the [browser and gateway acceptance](#run-the-integrated-browser-and-native-gateway-scenarios) separately. See the [operator guide](RUNBOOK.md#phase-7-steps-6364) for drain, pressure and privacy checks.

## Phase 7 Steps 65–66 acceptance

From the project root, run the offline checks first. These cover the measured JSON, matched pairs,
quota previews, PostgreSQL baselines and the existing single and specialist workflows.

```bash
source .venv/bin/activate
export PYTHONPATH=src
python -m pytest -q tests/test_phase7_benchmark.py tests/test_business_phase4.py
python -m voiceresolve.agentbench quota
python -m json.tool docs/phase7-benchmarks.json > /dev/null
```

For a fresh run, use the seeded demo database, the existing access file and the indexed commerce
and fintech policies. Start Ollama locally with the configured chat and embedding models installed.
The voice suite uses Mac system speech and the cached CPU INT8 Whisper Small and Tiny weights.
To populate missing caches once, run the following command with internet access. It only fetches model files.

```bash
python -c 'from faster_whisper.utils import download_model; [download_model(name) for name in ("small", "tiny")]'
```

```bash
bash scripts/business_db.sh start
eval "$(bash scripts/business_db.sh env)"
python -m voiceresolve.business check
ollama list
for suite in workflow retrieval voice agents; do
  python -m voiceresolve.agentbench.benchmark "$suite" --dry-run
done
```

Preview checks each suite against the current balance independently. The whole set requires 20 daily
model cases on these labels. Workflow uses zero, retrieval four, voice eight and agents eight.
The daily counter resets at UTC midnight. A preview never reserves cases. Use a fresh output
directory to retain earlier runs.

```bash
bench_dir="output/bench/$(date -u +%Y%m%dT%H%M%SZ)"
python -m voiceresolve.agentbench.benchmark workflow --strict --output "$bench_dir/workflow.json"
python -m voiceresolve.agentbench.benchmark retrieval --strict --output "$bench_dir/retrieval.json"
python -m voiceresolve.agentbench.benchmark voice --output "$bench_dir/voice.json"
python -m voiceresolve.agentbench.benchmark agents --strict --output "$bench_dir/agents.json"
```

Check each arm's passed count, errors and complete pairs. Expect 5 workflow, 2 retrieval,
2 CPU, 1 generation, 1 context and 20 agent pairs. Exit 1 indicates a runtime error or denied
admission. Quality misses are recorded and `--strict` makes them exit 2. The measured voice
trial missed both exact-reference checks. Read the [scorecard](MEASUREMENTS.md#phase-7-steps-6566)
and [local measurements](docs/phase7-benchmarks.json) before drawing conclusions.
