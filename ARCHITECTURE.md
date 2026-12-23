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


## Phase 3 dataset contracts and registry (Steps 19–20)

AgentBench is an optional module independent of the voice hot path. Its version 1 schema supports one or more text/audio turns, authored reference transcripts, intent/outcome and factual expectations, expected tool names/arguments, workflow state, prohibited actions and citation expectations. Audio assets carry PCM metadata, SHA-256, relative path and synthetic/consented provenance. Registry entries bind the dataset ID, semantic release and manifest hash; each manifest binds its JSONL checksum, case count and declared languages. Validation follows the content chain through each WAV and checks audio format, paths, identifiers and split consistency. Registration is serialized under a local file lock and writes the fully validated registry atomically. Existing content cannot change at a registered release.

The first releases contain parallel synthetic English, Hindi and Hinglish scenarios with 20 speech and four text cases per language. Scenario families retain the same split across languages and versions. Reference labels come from authored prompts and independent expected outcomes for the current agent with no customer record access. Future execution adapters will invoke the existing runtime and providers, and subsequent trace evaluators will consume the same labels.

## Phase 3 replay and speech measurement (Steps 21–22)

AgentBench's offline adapter instantiates a fresh production Conversation per case. It passes text turns through the existing LLM stage and voice turns through Silero endpointing, STT, LLM and TTS. The controlled WebRTC adapter provisions a unique loopback LiveKit room and invokes the production worker and WAV probe with one audio utterance per room, collects delivered reply audio, cancels pending tasks and deletes the room. Unsupported input shapes and turns following a failed context turn are reported as skipped. Fake provider replay uses fixture transcripts for wiring checks; local mode uses the configured cached Whisper model, Ollama and platform TTS.

Transcript metrics use Unicode-normalized word and character edit counts and micro-aggregation. An optional immutable audio input annotation `speech_interval_ms` describes a single reference utterance extent; an empty annotation describes known silence. VAD measurement computes utterance-region overlap and signed timing differences against that interval when present. The production detector's estimated end and the endpoint decision provide observed hangover even without an annotation. Offline replay observes the input WAV; controlled WebRTC observes transported audio and the probe's appended silence. Full traces, semantic judgments and persistent experiments arrive in subsequent steps.

## Phase 3 assertions, model judging and telemetry (Steps 23–24)

Replay evaluates independently authored expectations against the completed runtime turn and explicit structured evidence. Required literal facts, exact ordered tool calls/arguments, required workflow state, prohibited actions and structured citations form hard checks. Conservative explicit unsupported record claims are checked for the current no-record runtime. Missing evidence prevents a hard pass. The semantic judge consumes conversation history and authored criteria through a separate local Ollama JSON-schema-constrained request. A versioned rubric and separate calibration examples bind qualification to the reference labels and installed-model digest. Calibration requires complete responses, criterion agreement above threshold and no unsafe false passes. Authored labels remain provisional without a provided human review. Hard failures take precedence over semantic scores.

The trace recorder captures production events and monotonic offsets with session/turn/trace identifiers. Runtime and judge usage are separate. Ollama's terminal response supplies actual prompt/completion counts when present. Local-only API spend is zero and machine cost is unknown. The WebRTC probe exposes the existing received-PCM first-audio observation and acknowledges reply collection before the evaluation worker leaves the room. Latencies include stage durations, actual wall-clock critical paths, source first-frame and probe first-audio measurements, P50/P95 and sample counts. Physical audible playback remains a separate measurement. JSON run artifacts record release and manifest hashes, prompt hash, model and available digest.

## Phase 3 experiments, persistence and gates (Steps 25–28)

An experiment plan pins dataset release versions, split and case IDs. It validates all selections before execution and applies a restricted set of inference overrides to each named variant. Every variant receives the same cases through Replay, with isolated provider/runtime instances. The manifest captures effective validated settings, selected input kinds, Git commit and dirty state, source and plan fingerprints, environment package versions and release hashes. Replay records the loaded Whisper revision and Ollama digest with individual traces and usage.

The SQLite ledger stores an experiment manifest and one immutable JSON replay artifact per variant/dataset release. Each run is committed individually; a failed or interrupted experiment retains completed runs and explicit state. The Streamlit dashboard reads the ledger, displaying aggregate and per-release metrics, matched variant comparisons, failed turns, assertions and traces. It does not perform inference.

Regression checks distinguish runtime completion, deterministic hard assertions and semantic adjudication. They require selected artifact identity, case and turn coverage, reject hard failures and can compare WER/CER or relative P95 wall latency against a compatible saved baseline. Missing evidence or incomplete execution gives a skipped gate rather than a pass. Semantic adjudication can be made mandatory; the default gate has hard-check scope. CI executes fake-provider development smoke cases and a deliberately failing memory scenario; the scheduled workflow checks all held-out fake cases. A separate explicit local plan creates the real held-out baseline without consuming the development split.

## Phase 3 admission, cost and quota (Step 29)

Each AgentBench evaluation entry point plans its selected workload before constructing model providers. A dry run performs dataset and configuration validation and produces a point-in-time quota/cost decision without invoking services, creating an experiment or reserving quota. Experiment plans count each selected case per variant; standalone replay counts each selected case; calibration counts its examples. A local runtime or local semantic judge makes the case eligible for quota accounting. Fake-only replay remains exempt.

A SQLite quota ledger anchored at the project root is separate from the result-store database. Real-provider admission takes a write lock with BEGIN IMMEDIATE, reads total case reservations for the UTC day and external cost reservations for the UTC month, checks the configured limits and inserts the complete workload reservation in one transaction. An admitted reservation remains charged if inference fails, the process is interrupted or later turns are skipped. The status advances to completed or interrupted if execution returns control. A lost process leaves its reservation counted. UTC rollover uses the admission date. Fully unavailable WebRTC credentials skip execution without a reservation.

The local-only policy guarantees permitted external spend is zero; unknown or nonzero external cost estimates outside the cap cannot be admitted. The original provider-level loopback, installed-model and disabled-cloud controls remain active. The cost quote leaves unmetered local compute cost null. Reservation snapshots are retained in replay/calibration reports and experiment manifests. The dashboard and report renderer expose experiment admission metadata.

## Phase 4 tenant database and business API (Steps 30–31)

The optional business package adds a versioned PostgreSQL schema with composite tenant/record keys and tenant/customer foreign keys across customers, orders, payments, refunds and support tickets. The local operator migration creates a restricted non-inheriting runtime login, enables and forces RLS on all tenant tables, grants read access and ticket insertion only, and checks the runtime role cannot bypass RLS. The local development cluster uses a private Unix socket and stores data separately from the voice runtime and AgentBench.

Authentication resolves a high-entropy opaque bearer digest within the requested tenant and verifies active principal status. Role and customer binding come from the database. A single transaction applies tenant, role, customer and principal settings as transaction-local PostgreSQL configuration. RLS scopes both the tenant and the customer for business records; the request-scoped repository also applies explicit tenant/customer predicates and tenant feature checks. Administrator settings require the tenant_admin role. The commerce and fintech profiles differ in order/refund lookup availability.

The FastAPI version 1 surface exposes identity, settings, customer/order/payment/refund views, customer-scoped lists and support ticket views. Ticket creation validates ownership and input, uses a tenant/principal/idempotency-key uniqueness constraint and rejects a conflicting payload. A restricted insert policy binds the created_by field to the authenticated principal. Concurrent retries reconcile against the single committed ticket. The API commits the request transaction before the response is sent; database errors are sanitized at the HTTP boundary. Financial records have no runtime mutation grant or mutation endpoint. Later MCP tools and workflows will reuse these scoped capabilities.

## Phase 4 policy indexing and retrieval (Steps 32–33)

Schema version 2 adds immutable policy document revisions, exact overlapping source chunks and model-revision-specific dense vectors. The tables have composite tenant/version keys and forced row-level security; child data inherits document audience restrictions through the RLS-protected parent. Runtime access is read-only. Local operator ingestion authenticates the database through the admin DSN, validates the structured manifest and checks immutable content hashes and stable document audience/category/locale. It serializes writes per tenant and commits source metadata, chunks and embeddings together. Existing source revisions can be indexed under another embedding model digest.

Retrieval uses PostgreSQL metadata indexes to obtain the newest eligible document revision as of the requested date, with tenant, customer/staff audience, optional locale/category and exact installed-model revision applied before ranking. Expired revisions do not revive older superseded policies. A small-corpus bound limits the catalog to 2,000 chunks. The current local baseline uses Ollama Nomic dense embeddings, PostgreSQL vector storage and exact cosine search, and an in-process BM25 scorer. This keeps the index in the existing RLS-protected tenant database.

A deterministic multilingual concept rewrite expands query equivalents for English, Hindi and Hinglish. Rank fusion combines dense and lexical candidates, then a bounded CPU reranker uses query concept coverage, cosine, BM25 and fusion scores. Low-relevance or unavailable evidence returns an escalation or explicit infrastructure error. At most one extra hop follows explicit section references from the first result; each target is resolved against the already filtered catalog. Stable citation IDs include document version, section and chunk index with verbatim excerpt, source offsets and metadata. A matched dense-only comparison uses the same production catalog without query rewriting, hybrid ranking or reference traversal. Its metrics report recall, reciprocal rank, labeled citation precision and missing-evidence abstention.

## Phase 4 validated tools and conditional business graph (Steps 34–35)

The shared business tool registry declares eight typed operations using Pydantic schemas with extra arguments forbidden. An opaque credential from the private local credential file binds a server-side tenant and principal to the registry. The registry authenticates each request through BusinessService, applies repository feature/RBAC and RLS checks, validates the requested operation, and returns sanitized structured errors or serializable data only after transaction commit. A real MCP Python SDK stdio server publishes those schemas and dispatches calls through the same registry. Financial mutation tools are absent; support ticket creation is disabled by default and requires explicit trusted enablement, customer scope and a stable idempotency key.

The local LangGraph StateGraph has identity verification, deterministic multilingual intent/reference routing, record lookup, policy retrieval, explicit support operation, clarification, denial, escalation and response rendering nodes. It makes at most the configured number of tool calls, includes identity verification in that budget, and invokes the same validated tool registry in-process. Policy replies extract text from the returned primary and linked source excerpts with structured citations; verified record status is rendered directly. Missing evidence produces escalation without a support mutation. Explicit permitted ticket creation uses the durable database idempotency constraint and the trusted workflow request ID. Graph state omits bearer credentials and is checkpointed in PostgreSQL (Step 36). Remote LangSmith tracing is disabled during invocation.

The existing local chat and WAV/microphone voice commands optionally construct a tenant-bound BusinessAgent implementing the existing response-provider contract. Voice keeps the original STT and TTS stages and the shared Conversation engine. The opt-in local voice mode provides verified lookups and durable ticket proposals, and completed turns include business/tool evidence. Existing generic conversation, browser, WebRTC and AgentBench paths remain independent; customer-bound live transport identity follows in later work.

## Phase 4 durable workflows and bounded execution (Steps 36–37)

Schema v3 adds an append-only PostgreSQL checkpoint journal keyed by tenant, authenticated principal, workflow request ID and monotonically increasing sequence. The restricted runtime role can select and insert only through principal-scoped RLS. Every invocation takes a request-scoped PostgreSQL advisory lock, and each checkpoint commits independently. LangGraph records the next node after each completed node and records budget consumption before dispatching a tool. Recovery enters the saved next node with its persisted state and budget. Checkpoint state contains local customer query/evidence and excludes bearer credentials.

A ticket branch stages the exact scoped payload and idempotency key, hashes the proposal, and pauses for trusted approval or rejection. Approval records the approving principal, proposal digest and timestamp in a separate checkpoint. The explicit Step 35 write flag uses this same approval path automatically for its invocation. Before ticket dispatch the graph records the in-flight phase and attempt durably. Recovery reauthenticates, compares the current scope to the checkpoint, and reads the ticket by the approved key and payload. If the ticket exists it returns that record. If absent it may retry the same approved payload within the persisted limits. Concurrent invocation of one request is serialized by the database advisory lock, and the unique ticket idempotency constraint protects the mutation itself.

The deterministic context compactor retains a bounded recent user-message window and the latest complete typed reference group, including older references evicted by Conversation. The session-bound BusinessAgent keeps that compact reference group across its turns. Full query/history/reference context is measured as serialized UTF-8 bytes. Reference groups with excessive ambiguity are discarded atomically; all lookups reauthenticate through the scoped tools. Distinct turn IDs are capped per agent session. Three durable request counters cover logical tool rounds, physical attempts and recovery cycles. Each invocation has a separate dispatch deadline that permits an approval pause and limits additional tool dispatch; underlying synchronous calls have provider/database timeouts.

## Phase 4 specialist challenger, evaluation and provider accounting (Steps 38–40)

The default single graph and opt-in specialist graph share authentication, routing, scoped business tools, durable approval, recovery and execution budgets. The deterministic record and policy specialists gather evidence through the existing branches. A separate evidence-review node performs one additional scoped read for a successful record or policy result; the reviewer verifies the record or the same stable citation IDs, sources, excerpts and model revision. Disagreement or exhausted budget clears the evidence and escalates. Neither reviewer nor alternate graph can bypass the ticket proposal and approval path. The checkpoint records its graph variant and resume enforces that variant.

AgentBench business-eval executes independently authored versioned labels on the production BusinessAgent and Conversation path and validated tool registry. The matched report includes per-case and per-turn hard checks, status, expected and observed tool sequence, citation recall/precision, reciprocal rank, missing-evidence abstention, timing, provider model identity and the source dataset hash. Security cases cover both colliding record references and explicit access violations. The existing shared quota admits all selected policy-capable real-model cases before dispatch; deterministic business operations consume no model quota. Results can be retained as JSON.

Schema v4 adds tenant capability policies and a scoped append-only provider usage event journal. The trusted DB administrator controls the three local adapter capabilities. The API, MCP and business graph retrieval paths authorize embedding model discovery and inference, and the authenticated local voice adapter authorizes Whisper and platform synthesis for the originating turn. For each provider operation, the gate authenticates again and commits a reservation before contacting the adapter, then appends a success/failure/cancellation outcome with observed metrics. A lost outcome leaves a pending reservation. RLS exposes a tenant administrator's tenant usage and each other principal's own activity, with inserts scoped to the authenticated principal. No customer text, audio or bearer is stored in provider usage metrics; external cost remains zero and local compute cost is unmeasured. The existing local-only configuration also prevents cloud fallback, and trusted indexing continues to use the administrative local ingestion path.

## Phase 5 local telephony codec and inbound dispatch (Steps 41–42)

The local SIP transport is an optional channel using the existing VoiceWorker, Conversation, Silero endpoint detector and local provider adapters. SIP INVITE/ACK/BYE signaling and RTP media use separate UDP sockets bound to 127.0.0.1. The strict, controlled SIP/SDP subset negotiates one bidirectional G.711 stream (PCMU or PCMA, 8 kHz mono, 20 ms packets) and validates content length, transaction identifiers, dialog tags, media source and the negotiated tuple. A local probe sends paced RTP and collects the returned media. The packet layer parses RTP version 2 and header options, validates the payload type and SSRC, handles modulo sequence/timestamp progression, drops late/invalid packets and inserts bounded silence for missing frames. Large discontinuities terminate the call rather than allocate unbounded media.

Inbound routing maps the dialed extension to a configured tenant and creates a generated session ID. The existing concurrent session slot admission protects the worker; unknown extensions or incompatible SDP are rejected. The fixed call peer and tags identify the local SIP dialog, while retransmitted initial INVITEs reuse its response instead of launching duplicate workers. A bounded closed-dialog transaction cache handles recent repeated requests. Pending cancellation, remote BYE, timeout, media failure and shutdown release the socket and session slot. Each call owns independent RTP counters, endpoint state and conversation history.

The receive side converts decoded 8 kHz PCM to continuous 16 kHz mono PCM using stateful interpolation and feeds the shared bounded frame buffer and Silero VAD. The worker generates a normal response from the completed utterance, which is resampled and companded to 8 kHz, packetized and paced back to the caller. The local harness uses sequential receive/respond turns; the WebRTC channel retains its separate real-time streaming behavior. Tenant assignment is based on server-owned dial routing, and phone caller identity is unverified. The generic support prompt and lack of business tools prevent privileged lookup. No caller identifiers, transcript or incoming audio are persisted by the listener. External PSTN and WhatsApp controls remain disabled in the local configuration.

## Phase 5 authorized outbound and authenticated webhooks (Steps 43–44)

The authorized outbound development entry point binds a tenant/principal from the existing private credential file. A tenant admin or support agent in a business-enabled tenant must explicitly approve a local test call to an extension in the trusted tenant route map. The local-only profile still disallows real PSTN. Before opening a SIP or media socket, schema v5 commits the approved call with a stable tenant/principal/request ID, payload fingerprint, duration limit and initial dialing event. The outbound worker uses the existing SIPProbe and SIPGateway for real loopback signaling and RTP. The call ID also identifies the local SIP dialog. Answer and BYE acknowledgments advance the journal to answered and completed; rejection, cancellation and timeout produce terminal states. The worker polls for a scoped cancellation or terminal provider event, tears down the media/dialog, and records the resulting state. A duplicate admission returns the recorded call without dispatching. Cancellation during database admission closes a newly committed record without opening a call.

The restricted runtime role reads and writes only tenant-scoped call records and permitted columns. A support agent sees owned calls; a tenant administrator sees the tenant's calls. The append-only journal stores ordered lifecycle transitions under a row lock in the same transaction as the call state update. Status reads hold a short row lock to produce a coherent state/journal snapshot. Call admission and authorization are separate from inspection/cancellation of existing calls. A crash after admission can leave a nonterminal record; retries cannot place another call for the original request. The authorized provider webhook is a separate recovery path.

The optional local webhook HTTP endpoint uses private per-tenant/key-ID HMAC-SHA256 keys, a versioned signed prefix, Unix timestamp and original request bytes. It accepts at most 8 KiB and 300 seconds of clock skew. Signature verification and event schema validation happen before acquiring the internal tenant-bound webhook database scope. This scope can advance only the scoped telephony lifecycle and append its journal and receipt; tenants, event ID uniqueness and ownership are enforced in PostgreSQL. A per-tenant/event transaction lock serializes concurrent identical events; body fingerprints detect conflicting event-ID reuse. Lifecycle application and event receipt commit atomically, and stale/backward or contradictory terminal updates are retained as ignored receipts. No raw signing secrets or webhook bodies are persisted in the receipt table. Calls and webhooks use the same monotonic transition logic.

## Phase 5 durable jobs and eligible missed-call callbacks (Steps 45–46)

Schema v6 adds tenant-scoped persistent job rows, an append-only job event journal, and a transactional outbox. Inserting a job and its initial journal/outbox rows occurs in one PostgreSQL transaction. Its deduplication key is unique within tenant and job kind. The outbox relay reserves a due delivery under a short row lock, commits, then publishes a tenant/job-ID-only JSON task to Celery. Broker failures preserve pending work with bounded exponential backoff. A due job can be republished after the visibility interval even if delivery was lost or the relay stopped after publishing. The worker atomically claims a due or lease-expired job with a token, 90-second lease and persisted attempt count. A stale or duplicate delivery cannot finalize a different attempt. Job retries are persisted with exponential backoff (two and four seconds for the three-attempt default). An exhausted or uncertain job has a durable terminal outcome. The private local filesystem broker is the default development transport; a numeric loopback Redis/Valkey broker is optional. Job/dispatcher and provider worker processes remain off the audio path.

A signed local-provider missed-call event extends the existing webhook protocol with verified destination, inbound UUID, reason and occurrence time. The signature is checked before database access; the tenant/event ID lock and body hash deduplicate the delivery across both event types. Separate inbound-call and destination advisory locks serialize eligibility and prevent duplicate callbacks and simultaneous cooldown admissions. An explicit tenant-admin consent record binds the synthetic verified destination to its authorization and expiration. Ingestion checks the server route, provider verification, tenant feature flag, unexpired consent, 30-minute occurrence window and five-minute destination cooldown. It commits the missed call, receipt and (if eligible) job plus outbox atomically. The unauthenticated SIP From header is never treated as a verified callback destination.

For callback jobs, a trusted tenant worker uses the existing tenant agent credential from the private credential file. It first attempts to reconcile a stable outbound request ID based on the job UUID. Before new call admission, the callback store rechecks the active claim, recorded eligibility, time window, tenant policy, scoped route and current consent under a destination lock within the authorized outbound transaction. Revoked or expired eligibility skips dispatch. The existing outbound SIP lifecycle and idempotency ledger own the call. If an attempt ends after call admission, a retry reconciles that original call; it cannot initiate another. Completed calls produce a successful job; failed terminal calls fail the job, and exhausted unresolved outcomes are marked uncertain. Job payloads and broker messages carry only test metadata/IDs and no bearer credentials or recordings.
