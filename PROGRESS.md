# Progress

Phase 1 — 11 planned hours, target v0.1.0

| Step | Implementation | Hours | Status |
|---|---|---:|---|
| 01 | Repository skeleton, configuration and architecture decisions | 1 | Accepted for progression by developer |
| 02 | Provider/session/tenant/event contracts | 1.5 | Implemented; developer checks pending |
| 03 | Microphone, WAV processing and playback | 1 | Implemented; developer checks pending |
| 04 | Faster-Whisper multilingual STT adapter | 1 | Implemented; developer checks pending |
| 05 | Local and hosted LLM abstraction | 1 | Local Ollama adapter implemented; hosted implementations remain disabled; developer checks pending |
| 06 | Local TTS and optional hosted adapter | 1 | macOS adapter implemented; pronunciation review pending; hosted configuration disabled |
| 07 | Context manager and conversation memory | 1.5 | Implemented; real recall verified; developer checks pending |
| 08 | CLI, timing and contract tests | 2 | Implemented; real WAV conversations and fake microphone verified; hardware listening and mic checks pending |
| 09 | Local-only mode and disabled external provider control | 1 | Implemented; rejection and credential-free WAV execution verified; Wi-Fi-off check pending |

Phase acceptance gates (blueprint page 6)
- [ ] Microphone and WAV produce spoken replies; synthetic multilingual WAVs generated replies, real microphone/listening and quality review pending.
- [x] Replaceable/fake providers and multi-turn context work.
- [x] Timings and failures recorded.
- [ ] No external calls by default without credentials. Local policy and credential-free execution verified; physical network-disconnection check pending.

## Developer checkpoints

At each step, review the proposed design before implementation, then independently run the acceptance checks and inspect the results. Advance when the developer confirms the checkpoint.

Steps 02–05 form one developer acceptance block. Run the reproducible cases in [README.md](README.md#steps-0205-developer-acceptance) for the earlier components. Steps 06–07 have their own acceptance block in README.md. Interview questions are collected into one PDF at the end of each phase.

| Step | Developer task |
|---|---|
| 01 | Review architecture and defaults; run startup, pytest and rejection smoke checks. |
| 02 | Review identifiers, audio metadata and provider interfaces; demonstrate a fake provider contract. |
| 03 | Record and replay a short WAV; inspect format and duration and test invalid input. |
| 04 | Transcribe English, Hindi and Hinglish samples; inspect errors and measured time. |
| 05 | Run local Ollama prompts; test unavailable server and alternate model settings. |
| 06 | Listen to English/Hindi/Hinglish replies; compare pronunciation and inspect TTS output. |
| 07 | Run a multi-turn recall test and verify session isolation and context bounds. |
| 08 | Run microphone and WAV conversations; inspect stage timings and exercise a fake-provider failure. |
| 09 | Attempt hosted-provider/remote URL startup and verify rejection; rerun local pipeline without credentials. |

Steps 08–09 are implemented. See [acceptance commands](README.md#steps-0809-developer-acceptance) and [Phase 1 interview questions](output/pdf/VoiceResolve_Phase_1_Interview_Questions.pdf). Phase 1 developer acceptance remains pending.


## Phase 2 — Real-time voice engine (13 planned hours, v0.2.0 target)

| Step | Implementation | Hours | Status |
|---|---|---:|---|
| 10 | LiveKit rooms, participants, scoped access tokens | 1.5 | Implemented; real room and participant list verified, token tests passed |
| 11 | Voice worker and provider integration | 1.5 | Implemented; real one-turn two-participant WebRTC exchange verified |
| 12 | Media frames, resampling and bounded buffers | 1 | Implemented; fixed frame/resampling/overflow tests and real 48 kHz stereo WebRTC probe verified |
| 13 | Silero VAD and endpointing | 1 | Implemented; multilingual synthetic speech, silence-only rejection and real WebRTC endpoint verified |
| 14 | Incremental STT and partial transcripts | 1.5 | Implemented; real expanding-prefix partials and authoritative final transcript verified |
| 15 | Streaming LLM, sentence chunks and TTS | 1.5 | Implemented; ordered sentence synthesis and real streamed WebRTC reply verified |
| 16 | Barge-in, cancellation, stale audio invalidation | 2 | Implemented; real WebRTC replacement reply and source queue clearing verified |
| 17 | Natural fillers, silence, timeout and session limits | 1.5 | Implemented; truthful filler, idle/response timeout and local slot checks verified |
| 18 | Browser voice client and lifecycle tests | 1.5 | Implemented; real browser persistent microphone and lifecycle test verified |

Developer checkpoint for Steps 10–11: [acceptance commands](README.md#steps-1011-developer-acceptance). Verify room and token creation, compare room participants, run the real WAV probe and listen to the returned audio. Phase 2 acceptance gates remain pending; early WebRTC bidirectional exchange verified.


Steps 12–13 developer checkpoint: [acceptance commands](README.md#steps-1213-developer-acceptance). Verify 97 tests, normalized frames and overflow behavior, local VAD, a real stereo WAV reply and silence-only rejection. Next implementation is Step 14.


Steps 14–15 developer checkpoint: [acceptance commands](README.md#steps-1415-developer-acceptance). 118 tests pass; real long English utterance produced three partials, a final transcript and four TTS chunks on one WebRTC reply track. Next implementation is Step 16 (barge-in and cancellation).


Steps 16–17 developer checkpoint: [acceptance commands](README.md#steps-1617-developer-acceptance). 134 automated tests pass; actual barge-in, delayed filler and timeouts verified. Next is Step 18, browser voice client and lifecycle tests.


Step 18 checkpoint: [browser acceptance](README.md#step-18-developer-acceptance--browser-voice-client). 138 Python tests and 3 JavaScript state tests pass. The temporary Chromium tests used synthetic microphone audio and real local LiveKit/provider inference, with two completed responses in one session and a separate barge-in replacement. Developer acoustic and hardware checks remain pending. [Phase 2 interview questions](output/pdf/VoiceResolve_Phase_2_Interview_Questions.pdf).

Phase 2 acceptance gates:
- [x] WebRTC bidirectional audio, speech onset and endpoint on synthetic input; browser continuous capture verified.
- [x] Source-side barge-in invalidation, interrupted trace, replacement response and browser cleanup verified; physical audible stop remains unmeasured.
- [x] Truthful filler, idle/response timeouts, graceful disconnect and bounded local session admission checked.
- [x] Bounded media/text/audio queues, partial/final and latency events checked.
- [ ] Developer acceptance with actual microphone and speaker, multilingual quality and acoustic interruption latency.

Phase 2 implementation is complete; developer acceptance remains pending. Do not infer physical TTFA or barge-in latency from source queue timings.


## Phase 3 — AgentBench evaluation (15 planned hours, v0.3.0 target)

| Step | Implementation | Hours | Status |
|---|---|---:|---|
| 19 | Dataset schema, registry and versioning | 1 | Implemented; immutable release validation and atomic registration verified |
| 20 | English, Hindi and Hinglish datasets | 2 | Implemented; 72 synthetic cases including 60 WAVs and separate held-out scenarios |
| 21 | Offline replay and controlled WebRTC adapters | 2 | Implemented; isolated offline sessions and actual loopback WebRTC replay verified |
| 22 | WER, CER, VAD and endpointing metrics | 1.5 | Implemented; multilingual transcript errors and controlled speech/silence measurements verified |
| 23 | Deterministic assertions and calibrated model judges | 1.5 | Implemented; hard failures gate semantic verdict, multilingual local judge calibration measured |
| 24 | Trace capture, cost and latency measurements | 1 | Implemented; correlated traces, Ollama usage and real WebRTC first-audio timing verified |
| 25 | Experiment manager and model comparison | 1.5 | Implemented; matched real local context comparison completed |
| 26 | Persistent results and Streamlit dashboard | 1.5 | Implemented; SQLite run ledger and dashboard rendering verified |
| 27 | CI regression gates and nightly runs | 1.5 | Implemented; local smoke/nightly gates and deliberate failure verified; hosted workflow pending first remote run |
| 28 | Baseline report and held-out suite | 0.5 | Implemented; all 15 real held-out cases completed and baseline saved |
| 29 | Evaluation dry run, spend limits and quota enforcement | 1 | Implemented; atomic shared quota, dry-run preview and real local admission/rejection verified |

Developer checkpoint for Steps 19–20: [acceptance commands](README.md#steps-1920-developer-acceptance). 166 Python tests pass; all three 1.0.0 dataset releases validate. Phase 3 evaluation acceptance requires the remaining implementation, including replay, metrics, model comparisons, hard checks and regression gates.

Steps 21–22 developer checkpoint: [acceptance commands](README.md#steps-2122-developer-acceptance). 175 Python and 3 JavaScript tests pass. The local development refund samples and actual WebRTC replay completed; known speech-region and silence controls verified duration overlap and endpoint timing. Next implementation is Step 23.

Steps 23–24 developer checkpoint: [acceptance commands](README.md#steps-2324-developer-acceptance). 190 Python and 3 JavaScript tests passed. Real offline and WebRTC traces and token counts were verified. Qwen2.5:3b scored all 12 authored calibration examples with 75% agreement and three unsafe false passes, so it remains unqualified. Human-reviewed labels can be provided using the new calibration CLI. Next step is 25.

Steps 25–28 developer checkpoint: [acceptance commands](README.md#steps-2528-developer-acceptance). 197 Python and 3 JavaScript tests passed, including stored experiment and dashboard tests. The real context comparison produced 6/6 versus 3/6 passing hard checks. The real held-out baseline completed all 18 turns with 18 passing hard checks, 12 measured transcripts and 18 unjudged semantic verdicts. [Held-out baseline report](docs/agentbench-held-out-baseline.md). The CI workflow is configured and its commands were verified locally. Next implementation is Step 29.

Step 29 developer checkpoint: [acceptance commands](README.md#step-29-developer-acceptance). 208 Python and 3 JavaScript tests passed. A real local replay consumed one case under a one-case cap; subsequent preview and real execution were blocked, including with a different result-store path. The held-out dry run selected 15 cases without reserving quota. [Phase 3 interview questions](output/pdf/VoiceResolve_Phase_3_Interview_Questions.pdf) generated (35 questions, 5 pages).

Phase 3 implementation is complete. Developer acceptance remains pending. The remote GitHub Actions workflow has yet to execute, and semantic quality is unjudged until a reviewed model judge qualifies. Next phase implementation begins with Step 30.

## Phase 4 — Enterprise business agent (19 planned hours, v0.4.0 target)

| Step | Implementation | Hours | Status |
|---|---|---:|---|
| 30 | Multi-tenant database, scoped repositories, RBAC, provisioning | 3 | Implemented; PostgreSQL tenant/customer RLS, restricted role, two seeded tenants and credential rotation verified |
| 31 | Customer/order/payment/refund/support APIs | 1.5 | Implemented; actual local HTTP APIs, identity/feature denial and concurrent idempotent ticket creation verified |
| 32 | Policy ingestion, metadata filters and indexing | 1.5 | Implemented; versioned PostgreSQL policies, real local embeddings and scoped metadata filters verified |
| 33 | Hybrid retrieval, query rewrite, bounded multi-hop, rerank, citations | 2 | Implemented; real multilingual retrieval, scoped reference hop, citations and missing-evidence benchmark verified |
| 34 | MCP tools and validated business operations | 1.5 | Implemented; actual SDK stdio server and validated tenant/principal tools verified |
| 35 | LangGraph workflows and conditional routing | 2 | Implemented; conditional graph branches, idempotent support operation and actual tenant-bound local voice replay verified |
| 36 | Durable checkpoints, approval and recovery | 2 | Implemented; append-only PostgreSQL checkpoints, explicit approval/rejection, interrupted-write reconciliation and concurrent resume verified |
| 37 | Context compaction, tool/turn execution budgets | 1.5 | Implemented; bounded user context, session turns, durable round/attempt/recovery counters and dispatch deadline verified |
| 38 | Minimal specialist multi-agent challenger | 1 | Implemented; bounded opt-in evidence reviewer, shared durable budgets, disagreement and variant guard verified |
| 39 | Business, retrieval and security evals | 2 | Implemented; real matched AgentBench development run passed 20/20 cases for each variant |
| 40 | Tenant-scoped provider access and usage ledger | 1 | Implemented; schema v4 tenant provider policy, scoped append-only usage, actual metered WAV turn verified |

Developer checkpoint for Steps 30–31: [acceptance commands](README.md#steps-3031-developer-acceptance). 218 Python and 3 JavaScript tests passed. The optional Phase 4 PostgreSQL/FastAPI layer has two synthetic tenant profiles; isolated role and customer queries and read-only financial APIs were verified with actual PostgreSQL and local HTTP. Phase 4 business agent integration follows the later policy retrieval, tool and workflow steps.

Developer checkpoint for Steps 32–33: [acceptance commands](README.md#steps-3233-developer-acceptance). 229 Python and 3 JavaScript tests passed. The migrated demo database has 17 source revisions, chunks and 768-dimensional Nomic embeddings. Real direct and linked policy citations, staff/tenant restrictions and missing evidence were verified. [Development retrieval benchmark](docs/policy-retrieval-benchmark.md): Recall@3 100% for both modes, hybrid correctly abstained on all three no-evidence queries. Next Step 34.

Developer checkpoint for Steps 34–35: [acceptance commands](README.md#steps-3435-developer-acceptance). 238 Python and 3 JavaScript tests passed. Eight MCP tools are published by the actual stdio server; graph verified record lookup, cited policy, escalation and explicit idempotent ticket creation. The local voice runtime transcribed the synthetic order question and produced the scoped shipped-status reply. Next is Step 36, durable checkpoints, approval and recovery.

Developer checkpoint for Steps 36–37: [acceptance commands](README.md#steps-3637-developer-acceptance). 248 Python and 3 JavaScript tests passed. Demo PostgreSQL migrated to schema v3; staged approval and resume created a single ticket and the repeated resume returned its existing ID. Integration tests cover interrupted reads, simulated pre/post-commit crashes, concurrent resume, principal-scoped checkpoints and persisted execution limits. Next Step 38.

Developer checkpoint for Steps 38–40 and Phase 4 completion: [acceptance commands](README.md#steps-3840-developer-acceptance). 252 Python and 3 JavaScript tests passed. Real matched development runs passed all 20 cases per variant, including 11 security cases. Demo PostgreSQL migrated to schema v4; real metered Whisper and platform synthesis produced reservation and completion events under the same tenant/principal and turn. [Phase 4 interview questions](output/pdf/VoiceResolve_Phase_4_Interview_Questions.pdf) contains 42 questions across Steps 30–40.

## Phase 5 — Telephony and services (18 planned hours, v0.5.0 target)

| Step | Implementation | Hours | Status |
|---|---|---:|---|
| 41 | SIP, RTP, PSTN, mu-law/PCM and codec handling | 2 | Implemented; loopback G.711 PCMU/PCMA, 8 kHz PCM, RTP framing, wraparound and bounded loss verified |
| 42 | Inbound SIP dispatch | 2 | Implemented; actual local UDP SIP/RTP calls, scoped extension routing, VAD and shared runtime, bounded call cleanup verified |
| 43 | Authorized outbound calls and lifecycle | 1.5 | Implemented; scoped staff authorization, durable idempotency, real loopback outbound SIP, cancellation and timeout verified |
| 44 | Webhook authentication, replay protection and deduplication | 2 | Implemented; tenant HMAC, bounded timestamp skew, atomic event receipts, concurrent deduplication and monotonic lifecycle verified |
| 45 | Celery queues, retries, persistent jobs and backoff | 2 | Implemented; PostgreSQL job/outbox journal, real Celery worker, leased attempts, recovery and exponential retry verified |
| 46 | Eligible missed-call callback workflow | 1.5 | Implemented; signed provider missed-call events, tenant eligibility, explicit consent, transactional enqueue and idempotent callback verified |
| 47 | Human handoff and transfer summaries | 1 | Implemented; explicit human-intent interception, redacted transfer summary, durable staff queue and controlled SIP fallback verified |
| 48 | Consent, private recordings, retention and playback | 2 | Implemented; explicit synthetic consent, bounded private stereo RTP capture, scoped playback, revocation and expiration purge verified |
| 49 | WhatsApp ticket confirmations and follow-ups | 2 | Implemented; scoped synthetic consent, approved templates, durable notification jobs, idempotent simulated delivery verified |
| 50 | Telephony and failure integration tests | 1 | Implemented; full telephony/notification failure, provider-error, recovery, cross-tenant, and policy integration regressions passed |
| 51 | Billable operation approval, request limits and kill switch | 1 | Implemented; exact expiring hypothetical quotes, admin approval, atomic tenant daily limits and shared kill switch verified; external admission blocked by local policy |

Developer checkpoint for Steps 41–42: [acceptance commands](README.md#steps-4142-developer-acceptance). 266 Python and 3 JavaScript tests passed. Actual IPv4 loopback SIP INVITE/ACK/BYE and G.711 RTP completed for commerce with fake providers and fintech with real Whisper/Ollama/platform TTS. A separate-process listener and probe also completed; an unmapped extension returned SIP 404. Tests cover codec reference vectors, RTP loss/wraparound, unsupported SDP, concurrent call rejection, dialog-peer isolation, duplicate transactions, CANCEL and ACK-timeout cleanup. Live PSTN testing remains conditional upon provisioning. Next is Step 43.

Developer checkpoint for Steps 43–44: [acceptance commands](README.md#steps-4344-developer-acceptance). 276 Python and 3 JavaScript tests passed. Demo PostgreSQL migrated to schema v5; an approved outbound local call completed, and replay returned its original ID without dialing. Actual loopback HTTP provider events advanced an authorized synthetic call, acknowledged an identical duplicate, rejected conflicting/tampered/stale events, and ignored a late terminal callback. Tests cover concurrent admission/dedup, cancellation during admission and active calls, timeout, cross-tenant denial and atomic webhook rollback. Next Step 45.

Developer checkpoint for Steps 45–46: [acceptance commands](README.md#steps-4546-developer-acceptance). 284 Python and 3 JavaScript tests passed. Demo PostgreSQL migrated to schema v6. A real Celery worker using the private filesystem broker processed a persistent fixture with two injected failures and succeeded on attempt three. An authenticated synthetic missed-call webhook enqueued exactly one consented callback; duplicate delivery returned the original job and a real worker completed the local SIP call. Regression tests verified revoked consent, callback cooldown, expired leases, uncertain reconciliation, and interruption after call completion. Next Step 47.

Developer checkpoint for Steps 47–48: [acceptance commands](README.md#steps-4748-developer-acceptance). 291 Python and 3 JavaScript tests passed. Existing demo PostgreSQL migrated to schema v7. The real local human-support utterance created a staff queue entry and controlled fallback, and the consented call produced a 15.2355-second private stereo PCM recording. Staff accepted and resolved the handoff; private WAV export (0600) and playback denial after revocation were verified. Regressions cover consentless calls, request fingerprint changes, tenant/role access, active-call withdrawal, expired media purge, and exact SIP dialog isolation. Next Step 49.

Developer checkpoint for Steps 49–51 and Phase 5 completion: [acceptance commands](README.md#steps-4951-developer-acceptance). 299 Python and 3 JavaScript tests passed. Demo PostgreSQL migrated to schema v8. The fresh fintech Celery worker completed both approved simulated WhatsApp templates and the confirmation replay reused the existing notification. An administrator-approved hypothetical billable quote was denied by the local-only external admission check. Integration tests verified the shared quota lock, kill-switch suppression of queued work, consent withdrawal, delivery reconciliation, exhausted job cleanup and real SIP provider-error no-redial behavior. [Phase 5 interview questions](output/pdf/VoiceResolve_Phase_5_Interview_Questions.pdf) contains 42 questions across Steps 41–51.

## Phase 6 — Mobile and SaaS dashboard (13 planned hours, v0.6.0 target)

| Step | Implementation | Hours | Status |
|---|---|---:|---|
| 52 | React Native foundation, authentication, navigation | 1 | Implemented; bare React Native scaffold, tenant bearer sign-in and auth-scoped navigation, mobile tests and Android bundle verified |
| 53 | LiveKit native audio, permissions, scoped tokens | 2 | Implemented; authenticated tenant/principal session API, microphone publication contract, release paths and actual issued-token local WebRTC exchange verified; device checks pending |
| 54 | Call UI, transcripts, history and resolution summaries | 2 | Implemented on Android; live transcript/resolution projection, authenticated business calls and durable owner-scoped history verified |
| 55 | Mobile interruption, reconnection and lifecycle tests | 1 | Implemented on Android; native interruption guard, bounded same-room reconnect, retry and idempotent lifecycle teardown tested; physical reconnect acceptance pending |
| 56 | Next.js dashboard and tenant admin authentication | 1.5 | Implemented; local Next.js BFF, administrator authentication, opaque sessions and tenant isolation verified |
| 57 | Live calls, recordings, business configurations | 1.5 | Implemented; tenant live call metadata, consent-bound audio playback, scoped feature and local service configuration verified |
| 58 | Vercel AI SDK investigation streaming interface | 2 | Implemented. The tenant-scoped specialist workflow streams progress and verified evidence. |
| 59 | Web and mobile E2E scenarios | 1 | Implemented. Isolated Chromium and native-gateway scenarios cover the shared voice runtime. |
| 60 | BYOK UI, spending dashboard and warnings | 1 | Implemented. Request-only settings, encrypted credentials, local usage and exact quote review. |

Developer checkpoint for Steps 52–53: [acceptance commands](README.md#steps-5253-developer-acceptance). 301 Python, 3 browser and 10 mobile tests passed. TypeScript checking, bare Metro Android/iOS bundling and the ARM64 debug APK build passed. LiveKit and navigation modules autolink on both platforms. iOS native build requires full Xcode. APK inspection confirmed the native WebRTC library and microphone permission. A real authenticated local LiveKit user joined the shared worker, published synthetic speech on the persistent microphone track, received 7.06 seconds of reply audio and released the room. No Android emulator/device was attached during verification. Native microphone/playback and ADB ICE/TCP acceptance remain pending. Next Step 54.

Developer checkpoint for Steps 54–55 (Android): [acceptance commands](README.md#steps-5455-developer-acceptance). Demo schema migrated to v9 and enforced RLS. Actual local authenticated speech using the business call mode returned the verified shipped status for order VR-4812 and saved the completed call. Actual local continuous-microphone interruption saved one interrupted turn and one completed replacement. The isolated full Python suite (302), browser tests (3), mobile tests (19), Android typecheck, Metro bundle and ARM64 debug build passed. Both probe records were read through a restarted gateway. The connected Android device remained locked during verification. Mobile lifecycle tests cover stale audio, transient polling failure, mute restoration, reconnect timeout, access loss, backgrounding and repeated teardown. Next Step 56.

Developer checkpoint for Steps 56–57: [acceptance commands](README.md#steps-5657-developer-acceptance). Demo schema migrated to v10 and enforced RLS. All 305 Python, 3 browser-state, 19 mobile and 4 dashboard tests passed. The Next.js production build and Chromium browser test passed against an isolated PostgreSQL fixture and genuine local LiveKit room. The live table refreshed after the mobile room ended, a consented synthetic stereo recording decoded, and an administrator feature change persisted and was restored. Tenant isolation and administrator-only access were exercised through the actual browser/server integration. Next Step 58.

Developer checkpoint for Steps 58–60. The local demo migrated to schema v11 with enforced RLS. The default suite passed 307 Python tests and skipped the opt-in test, which passed separately. All 26 JavaScript tests and the Next.js production build passed. The [acceptance commands](README.md#steps-5860-developer-acceptance) cover the isolated Chromium and native-gateway scenarios. Chromium verified voice interruption and cleanup, scoped dashboard streaming, recordings, configuration, masked BYOK setup and exact quote approval. Real local WebRTC probes verified the shipped status for VR-4812 and saved completed and interrupted call history. Android typechecking, Metro bundling and an ARM64 debug APK build passed. Physical-device checks require a connected Android device or emulator.

## Phase 7 — Production reliability and controlled improvement

| Step | Deliverable | Status |
|---|---|---|
| 61 | Compose, health checks and configuration | Implemented. Compose configuration validated, database migration repeated and native dependency probes exercised. Docker Engine startup awaits a Docker host. |
| 62 | OpenTelemetry, Prometheus, Grafana and logs | Implemented. Local OTLP, Prometheus scrape, Grafana provisioning and datasource checks, Jaeger lookup and alert rules verified. |

[Acceptance commands](README.md#phase-7-steps-6162-acceptance) · [Deployment and monitoring guide](RUNBOOK.md#phase-7-steps-6162). Steps 63 and 64 follow below.

Final checks for 61–62: 317 Python tests passed. The opt-in integration scenario passed separately with Chromium, LiveKit and the native gateway. The collector received speech recognition, first audio and completed-turn samples during the real calls. All 26 JavaScript tests passed, along with Android and dashboard type checking, the standalone dashboard build, Python wheel packaging and three Prometheus rule checks. A dedicated Compose CI workflow exercises the container build, database, service health and signal delivery on a Docker host.

### Steps 63–64

| Step | What changed | What passed |
|---|---|---|
| 63 | Shared browser and Android room limit, bounded admission and media pressure, shared Whisper instance, graceful drain and call-capacity dashboard | Five simultaneous WebRTC sessions returned audio and saved owner history. The sixth start received HTTP 503. Real SIGUSR1 drain, voluntary release, forced cancellation and queue-overflow tests passed. |
| 64 | Injection checks, retrieval filtering, redacted transcripts and evaluation traces, tenant and principal access tests | Adversarial, PostgreSQL RLS, redaction and cross-identity tests passed. |

Default run: 342 passed, 2 opt-in tests skipped. Both opt-in tests passed separately. JavaScript suites: 4 dashboard, 19 mobile and 3 browser-state checks passed. Both TypeScript checks and local dashboard provisioning passed. The late Chromium SSE capture failure was fixed by teeing the same response before the UI consumes it.

[Acceptance commands](README.md#phase-7-steps-6364-acceptance) · [Runbook](RUNBOOK.md#phase-7-steps-6364) · [Load results](MEASUREMENTS.md#phase-7-steps-6364). Next planned step: 65.

### Steps 65–66

AgentBench now compares CPU Whisper models, full and compact prompts, dense and hybrid
retrieval, batch and streaming replies, fixed and LangGraph workflows, and single and
specialist agents. Both agent arms passed 20/20. Both prompt variants missed strict
reference recall. [Acceptance commands](README.md#phase-7-steps-6566-acceptance) ·
[Measurements](MEASUREMENTS.md#phase-7-steps-6566) · [Paired results](docs/phase7-benchmarks.json).
Next planned step is 67.
