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

## Steps 08–09

- Use `voice INPUT.wav --output-dir /tmp/vr-replies --play` or `voice --mic --seconds 5 --turns 2 --output-dir /tmp/vr-replies --play`.
- Output JSON identifies the response WAV and reports the transcript; events go to stderr. Keep transcript data local when working with real customers.
- If a provider fails, check the correlated stage and turn failure events. Fix the provider and rerun. Failed STT, LLM and TTS turns leave conversation history intact.
- Localhost is translated to numeric IPv4 loopback; use an explicit IPv6 loopback origin if Ollama is bound only to IPv6.
- Verify cached STT files, installed local Ollama tag, platform voices and disabled Ollama cloud features before attempting the Wi-Fi-off acceptance test.

## Steps 10–11

- Install the optional LiveKit SDKs with `python -m pip install -e '.[dev,live]'`. On macOS install the server with `brew install livekit`.
- Run `livekit-server --dev --config config/livekit.local.yaml` in a separate terminal. Signal port 7880 and media ports 7881/7882 must be available.
- Set LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET in each terminal using the documented local development credentials. Cloud and other remote signal URLs are rejected.
- Create a new scoped room, start the worker, wait for its ready event and run the WAV probe. Restart the worker for each explicit turn. The SDK may print unrelated video-codec warnings; inspect the JSON voice events and return codes to assess the audio exchange.
- Both clients disconnect on completion or failure. The temporary server used during automated integration was shut down after the test.

## Steps 12–13

- Run `python -m voiceresolve vad INPUT.wav --output /tmp/utterance.wav` to exercise the same first-utterance detector offline. No speech produces a JSON false result; the output is only written when speech is confirmed.
- The model comes from the installed Faster-Whisper v6 ONNX asset. No Torch or separate model download is needed.
- If a live turn fails with MediaOverflowError, review buffer capacity and consumer throughput. The application intentionally aborts an overflowed utterance. VOICE_MEDIA_BUFFER_FRAMES defaults to 50 (1 second).
- Use VOICE_VAD_THRESHOLD, VOICE_VAD_MIN_SPEECH_MS and VOICE_VAD_SILENCE_MS to tune false triggers and endpoint latency. The default 500 ms decision is rounded to the next 32 ms model window. For natural pauses longer than the threshold, the first endpoint finalizes the turn.
- A silence-only live probe emits vad.no_speech and disconnects without invoking STT. Restart the worker for another turn.

## Steps 14–15

- Run `python -m voiceresolve voice INPUT.wav --stream --output-dir /tmp/replies --play` for streaming generation and sentence synthesis without a LiveKit room.
- The live worker automatically emits partial transcripts, one final transcript and streaming sentence/chunk events. Partial/final logs include user speech as text.
- Configure VOICE_STT_PARTIAL_INTERVAL_MS to tune decode frequency. Partial inference is prefix re-decoding, and only one attempt runs at once. A slow attempt can outlive the endpoint and must finish before final inference.
- VOICE_LLM_SENTENCE_MAX_CHARS and VOICE_TTS_CHUNK_QUEUE_SIZE constrain text and synthesized audio work. A provider failure aborts the reply; the live probe requires the authenticated room worker identity and reliable completion marker before saving.
- Start a fresh worker before each probe. If the LiveKit connection fails, check that the local server is running and both terminals export the same loopback URL and local credentials.

## Steps 16–17

- Use the WAV probe --interrupt and --interrupt-after flags to reproduce overlapping speech. The second WAV is published after energy in the first reply is observed. Disable the filler for testing interruption of main content.
- The worker emits barge_in.detected (speech evidence duration), playback.interrupted (source queue invalidation), playback.track_unpublished and related turn IDs. The probe saves only the completed replacement WAV.
- Set VOICE_LIVE_FILLER_DELAY_MS=0 to disable delay fillers, or a small value to exercise the truthful filler with the local model. The main generated message excludes filler text.
- Check session.timeout reasons idle, speech, response or session_deadline. Session and utterance limits release the room and local worker slot. A worker exits after one completed reply; restart for a new session.
- Ctrl+C or SIGTERM gracefully disconnects the CLI; keep the worker response/overall deadlines to bound abrupt network loss where the LiveKit server allows reconnection.

## Step 18

- Install browser assets with `npm ci --prefix web` from the project root. Start the local LiveKit server and run `python -m voiceresolve live-web --port 8765` with the local LiveKit credentials exported. Open http://127.0.0.1:8765.
- Grant microphone permission only when starting a call. If browser autoplay is blocked, use Enable audio playback. Use End call to release microphone, worker and room; mute/unmute keeps the current session.
- The gateway creates unique rooms and restricted user tokens; the browser never receives the API secret. Session events require the session capability and contain transcript text locally.
- On idle, slow response, connection loss or session limit, the worker and room terminate and the page returns to ready state. If the gateway exits, restart it and begin a new call.
- Run `npm test --prefix web` and `python -m pytest -q`. The optional headless browser smoke test is documented in README.md.
