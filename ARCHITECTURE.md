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

Configuration, contracts, audio, transcription runtime, Whisper and Ollama adapters are implemented. macOS TTS and bounded conversation memory are implemented. Complete voice orchestration follows in Step 08. Audio inputs and outputs carry sample rate, channels and encoding. The STT baseline expects normalized 16 kHz mono PCM. Async boundaries support future streaming and cancellation. Session identity is explicit even for the single local development tenant. Timing uses monotonic clocks and metadata-only events by default. Future events and APIs will be versioned, starting with Step 02.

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
