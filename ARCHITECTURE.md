# Architecture

## Phase 1 objectives and scope

Build a reusable local audio-to-audio turn pipeline with English, Hindi and Hinglish support, substitutable providers, session memory and stage timings. Target release v0.1.0, 11 planned hours (blueprint page 6).

## High-level design

```mermaid
flowchart TD
    A["Microphone or WAV"] --> B["Normalize audio"]
    B --> C["STT provider"]
    C --> D["Turn orchestration and context"]
    D --> E["LLM provider"]
    E --> F["TTS provider"]
    F --> G["Playback"]
    D --> H["Timing and lifecycle events"]
```

## Low-level design (planned)

| Component | Responsibility |
|---|---|
| config | Immutable validated settings and local-only startup policy |
| contracts | Audio metadata, tenant/session/turn/trace identifiers, event schema and provider interfaces |
| audio | Microphone, WAV validation, resampling and playback |
| providers/stt | Transcribe normalized audio into text with language metadata |
| providers/llm | Generate replies using structured context |
| providers/tts | Synthesize text into audio with format metadata |
| context | Session-scoped conversation history with bounded context |
| runtime | Coordinate turns, cancellation, timeouts and lifecycle events |
| CLI | Wire dependencies and run microphone or WAV conversations |

Configuration, contracts, audio, transcription runtime, Whisper and Ollama adapters are implemented. macOS TTS and bounded conversation memory are implemented. The voice CLI now orchestrates the complete batch pipeline through the conversation object using the same turn for all stage events. Audio inputs and outputs carry sample rate, channels and encoding. The STT baseline expects normalized 16 kHz mono PCM. Async boundaries support future streaming and cancellation. Session identity is explicit even for the single local development tenant. Timing uses monotonic clocks and metadata-only events by default. Future events and APIs will be versioned, starting with Step 02.

The LLM protocol accepts immutable structured messages and turn identity. Ollama uses non-streaming local chat, checks the installed model list before submitting prompts, bounds request time and generated tokens, and disables redirects and environment proxies. Hosted providers can implement the same protocol when BYOK policy is available; the current configuration rejects them. Ollama server cloud features should also be disabled for the local profile.

## Technology decisions

| Layer | Selected baseline | Alternative and trade-off |
|---|---|---|
| Runtime | Python 3.12 with asyncio | TypeScript is suitable for clients and gateways |
| STT | Faster-Whisper small, CPU INT8 | Smaller base model trades accuracy for speed; benchmark later |
| LLM | Ollama qwen2.5:3b candidate | Local smaller model can reduce latency; hosted adapters require explicit policy |
| TTS | macOS platform voices | Piper or another local engine can replace platform TTS after quality tests |
| Transport | Local microphone/WAV | LiveKit in Phase 2 |
| Testing | pytest and fake providers | Real inference tests provide hardware-specific evidence |

## Forward compatibility

- Phase 2: reuse provider contracts and CLI with LiveKit, Silero VAD, streaming and barge-in.
- Phase 3: AgentBench calls the same core via replay adapters and consumes versioned traces.
- Phase 4: LangGraph owns durable business decisions; MCP tools independently enforce tenant permissions.
- Phase 5: SIP and background jobs use shared voice runtime. Telephony, messages and recording require consent and policy.
- Phase 6: React Native and Next.js consume versioned API/event streams.
- Phase 7: compose, observability, load and regression testing, CPU experiments.

## Testing and acceptance

Unit tests cover configuration, normalization, memory and policy. Provider contract tests use deterministic fakes. Real smoke tests cover microphone and WAV playback, three languages, multi-turn context, provider failures and timing. Default runtime must remain local with external features disabled. Record actual evidence before marking phase acceptance complete.

The macOS adapter uses installed platform voices, temporary files and a bounded subprocess lifetime; output is 16 kHz mono PCM16. The conversation object owns a session and system instruction, retaining complete user/assistant pairs in memory. The limit defaults to six turns, including the current turn, and generation is serialized per conversation. Failed generation leaves history intact.

A voice conversation serializes complete turns. It normalizes audio, transcribes, builds bounded context, generates and synthesizes the reply, then commits context only after valid speech is produced. Stage and total batch events use one turn and trace identity. The CLI writes a uniquely named WAV and optionally emits separate playback timings.

Local policy is validated at startup and at adapter construction; the Ollama HTTP origin is resolved to numeric loopback before requests. The installed-model check, no redirects or environment proxies, local-only Whisper model resolution and installed platform voices enforce the local provider boundary. Ollama server cloud settings and host-level network access are deployment responsibilities.


## Phase 2 room transport (Steps 10–11)

The local LiveKit server hosts one worker and user in each tenant/session-scoped room. A room management CLI creates two-seat rooms and lists participants; separate short-lived join JWTs bind each identity to that room and permit audio publication/subscription. User join grants deny data publication; the worker can send a targeted reliable reply-completion message (Step 15). Join grants deny room administration. Numeric loopback signaling is mandatory in the local profile.

```mermaid
flowchart LR
    A[WAV probe] -->|WebRTC audio| R[Local LiveKit room]
    R -->|Subscribed audio| W[Voice worker]
    W --> C[Conversation]
    C --> S[Whisper]
    S --> L[Ollama]
    L --> T[Platform TTS]
    T --> W
    W -->|WebRTC reply track| R
    R -->|Subscribed reply| A
```

The initial worker owns one Conversation, one scoped session and the same injectable provider interfaces as the offline CLI. The probe declares the explicit utterance sample count in its track name; the worker accepts audio only from the expected participant and captures that bounded duration. Audio is published in 20 ms frames and subscribed at 16 kHz mono. The probe waits for the reply track to be unpublished before disconnecting, allowing the worker to finish playback and cleanup. Rooms, workers and peers have bounded lifetimes; Steps 12–13 extend this transport with bounded media framing and speech endpointing; continuous capture and interruption semantics follow in later steps.

## Media frames and speech endpointing (Steps 12–13)

The WAV source normalizes once using the existing polyphase resampler; LiveKit subscribes with 16 kHz mono output. PCMFramer retains partial samples between chunks and produces exact 20 ms transport frames, preserving the final partial capture without padding it into the input duration. The sender pads only complete codec frames and appends quiet audio for the receiver. The application FIFO is bounded (50 frames, or one second by default). Overflow aborts the turn and produces media.failed instead of silently truncating queued speech. The SDK has a separate bounded internal queue whose drops are not exposed by the application.

Silero receives 512-sample windows (32 ms) assembled from transport frames, with left context and recurrent hidden/cell state private to each stream. A CPU ONNX session loads the v6 model from Faster-Whisper's installed assets and is reused across detectors. Minimum consecutive speech, pre-roll, hysteresis, trailing silence and maximum utterance duration are configurable. After confirmation, a single endpoint trims excess trailing quiet audio and is forwarded to the conversation. Silence-only input ends without STT. The worker allocates a turn before VAD so speech, endpoint and provider events share correlation IDs. The endpoint audio-offset duration describes received samples and excludes network delay and audible first audio.

## Incremental transcription and streamed speech (Steps 14–15)

Confirmed VAD audio is exposed as a bounded prefix snapshot. IncrementalSTT starts at most one tentative Whisper decode every configured amount of additional audio, with no waiting queue. Partial results may revise earlier words, and final inference waits for the active decode, shares the same model and transcribes the endpointed audio at the original beam size. Only the final transcript enters conversation history. Partial/final events include transcript text and share the scope and turn identity.

Ollama retains the installed-local-model gate for both batch and NDJSON streaming. Its content deltas accumulate in order, and a valid done marker is required. Sentence boundaries (including Devanagari punctuation) and a text-size limit feed a bounded queue to the existing TTS provider; a second bounded queue feeds one ordered audio publisher. Generation and synthesis can overlap delivery; completion commits the complete conversation pair, and provider or delivery failure before completion leaves history intact. The offline voice --stream option shares this runtime.

The LiveKit worker publishes one unknown-duration reply-stream audio track; the probe subscribes and drains media concurrently. After draining the audio source, the worker sends a reliable completion packet identifying its own track, targeted to the user, and unpublishes. The probe requires the appropriate room worker's marker and track end, with a bounded receive buffer and duration. This handles missing SDK EOS and rejects incomplete streams without a success marker. Worker tokens allow data signaling; user tokens remain media-only. Playback first-frame timing marks submission to the WebRTC source, not receipt at the speaker.

## Interruption and session lifecycle (Steps 16–17)

The room worker keeps a replacement utterance receiver active while its response task runs. After VAD confirms new speech, it synchronously invalidates the old publisher, clears the native AudioSource queue, cancels the response and its child tasks, and publishes an authenticated interruption marker for the old reply track before unpublishing. Each frame submission checks publisher ownership. The probe discards the interrupted reply and accepts only the replacement track's completion. The turn trace records related turn identity, source-submitted and estimated-drained audio duration; this is an estimate of server-side playout, excluding confirmed remote audio. Conversation commits only after the completion/drain callback succeeds. Cancellation of native Whisper work is cooperative at its async boundary; the native decode drains under serialized admission without publishing an obsolete result.

A one-shot truthful filler can precede a slow response. It uses the same ordered publisher lock and is omitted once the main response is ready. Filler text does not enter LLM history. Room lifetime, initial idle time, speech onset, response deadline and total attempted utterances are bounded. A local process slot lock enforces the configured worker concurrency cap across processes sharing the same local temp directory. An observed peer disconnect or CLI shutdown cancels pending tasks and disconnects the room; abrupt network loss may be reported after LiveKit reconnect grace. The WAV probe transport can interrupt one response with a new user speech track and returns one completed spoken reply per invocation; the browser gateway uses the continuous microphone mode described below.

## Browser room gateway and continuous capture (Step 18)

The aiohttp gateway binds to local loopback, provisions unique tenant/session rooms, starts a continuous worker and issues a short-lived scoped user token. Browser session status and stop endpoints require an independent opaque capability; cross-origin mutation requests and untrusted Host values are rejected. The local LiveKit JS SDK and application assets are served together without a runtime CDN. Session events are a bounded in-memory sequence.

The browser publishes a persistent utterance-stream microphone track with echo cancellation, noise suppression and automatic gain requested from the browser. The existing worker receiver keeps one bounded media producer alive across VAD endpoint cycles and retains partial-window carryover. The existing response ownership, context, filler, timeout and interruption mechanisms are reused. Completed replies commit in one session; on a completed response the worker continues listening until idle, explicit browser disconnect or the utterance/session limit. The browser attaches only worker audio, immediately detaches the SID named in an interruption marker, and detaches/stops tracks on End Call. Partial text and completed responses are projected from correlated events; stale interrupted results do not replace newer turns.

Phase 2 manual acceptance requires real mic and speaker quality, including acoustic echo and audible stop latency. The deterministic headless browser tests exercise the same local LiveKit and provider pipeline with synthetic audio.
