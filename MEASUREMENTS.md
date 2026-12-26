# Measurements

## Verified evidence

Initial voice inference measurements appear below. Configuration verification on 2026-12-21 (macOS arm64, Python 3.12.14): 16/16 pytest cases passed, and startup succeeded with defaults and with the sourced .env.example. These are functional checks.

## Planned evidence

Capture date, hardware, Python/model versions, input language and duration, warm/cold state, sample count, STT/LLM/TTS/playback timings, end-to-end duration and failures. Publish latency percentiles only with sample size and measurement boundary.

See LATENCY_BUDGET.md for blueprint targets.

## Step 02–04 evidence — 2026-12-22

macOS arm64, Python 3.12.14, Faster-Whisper 1.2.1, small multilingual CPU INT8, beam size 5. Source: synthetic macOS Rishi (English) and Lekha (Hindi/Hinglish) speech. One clip per language, same model instance; English repeated warm. STT stage includes model load on the first clip. No percentile is claimed.

| Clip | Audio (s) | STT (s) | RTF | Hypothesis |
|---|---:|---:|---:|---|
| English, cold | 2.219 | 3.768 | 1.698 | I want to check my refund status. |
| Hindi, warm | 2.314 | 3.416 | 1.476 | मुझे अपने और्दर की जानकारी चाहिए |
| Hinglish, warm | 3.661 | 3.918 | 1.070 | मेरा पीमेंट सक्सेस्फल हूँा लेकिन अधर कनफर्म नहीं हूँा |
| English, warm | 2.219 | 2.599 | 1.171 | I want to check my refund status. |

Hindi reference: मुझे अपने ऑर्डर की जानकारी चाहिए। Hinglish reference: मेरा payment successful हुआ लेकिन order confirm नहीं हुआ। All clips produced text; Hindi and Hinglish had errors. This synthetic sample does not establish real-user accuracy. Microphone and speaker hardware tests remain pending. Automated tests: 24 passed.

## Steps 02–05 combined block — 2026-12-22

Automated verification: 36 tests passed, including 12 new LLM cases. A synthetic English WAV was converted from 48 kHz stereo PCM16 to 16 kHz mono PCM16. Source duration 2.219271 s; normalized duration 2.219313 s. Faster-Whisper small CPU INT8 returned the exact English reference twice using one model instance: 3.958 s on first inference (RTF 1.78), 2.975 s on the second (RTF 1.34).

Live local Ollama `qwen2.5:3b` passed request/response integration. Timings below include the installed-model check and complete generated reply. Server model residency was not controlled.

| Prompt | Configuration | Elapsed (s) | Observation |
|---|---|---:|---|
| English refund status | Initial prompt | 10.050 | Requested order or transaction reference |
| Hindi order information | Initial prompt | 3.952 | Invented identifiers; failed quality check |
| Hindi order information | Initial prompt | 3.506 | Unclear response; failed quality check |
| Hindi order information | Revised support prompt, temperature 0.2 | 2.839 | Requested order reference; awkward Hindi wording |
| Hindi order information | Revised support prompt, temperature 0.2 | 1.569 | Requested order reference; awkward Hindi wording |

The prompt adjustment improved these two Hindi samples but does not establish reliable factual grounding or multilingual quality. The Phase 4 business tools and policy layer will be needed for verified customer facts. Only one local chat model and one Whisper model were installed; alternate-model comparisons, microphone and playback, real multilingual speech, offline network-disconnection tests, and silence/noise quality checks remain developer acceptance tasks. Hosted inference remains disabled.

## Steps 06–07 observed results

| Check | Result |
|---|---|
| Automated suite | 46 passed |
| English TTS (Rishi) | 377 ms; 2.46 s output |
| Hindi TTS (Lekha) | 254 ms; 2.10 s output |
| Mixed-script Hinglish TTS (Lekha) | 246 ms; 3.85 s output |
| All three output files | 16 kHz, mono, PCM16 |
| Actual Ollama recall | VR-4812 correctly recalled; first turn 3.80 s, second 0.90 s |
| Context contract | Isolation, bounded history, provider failure preservation and concurrent turns passed with fake provider |

Measurements are local single-run observations. Listening and pronunciation review remain pending. The first chat attempt from the sandbox could not connect to loopback; permitted loopback execution succeeded. The hosted provider remains disabled by the local-only profile.

## Steps 08–09 observed results

Five synthetic WAV inputs, single CLI session, cached Faster-Whisper small CPU/INT8, local Ollama qwen2.5:3b and platform TTS. Usual OpenAI, Anthropic, Hugging Face and Ollama API key variables explicitly unset. Timing values in seconds, one run each.

| Input | STT | LLM | TTS | Batch turn | Reply WAV duration |
|---|---:|---:|---:|---:|---:|
| English refund status, cold STT | 4.138 | 1.056 | 1.046 | 6.241 | 6.51 |
| Hindi order information | 3.384 | 3.073 | 0.601 | 7.059 | 7.93 |
| Hinglish payment confirmation | 3.784 | 5.028 | 0.553 | 9.366 | 13.99 |
| Spoken reference 4812 | 2.644 | 0.882 | 0.506 | 4.032 | 7.23 |
| Reference recall | 2.591 | 0.882 | 0.485 | 3.959 | 7.12 |

All five turns emitted correlated events and produced a WAV. English refund transcription was exact. Hindi and Hinglish transcription had substitutions and awkward LLM wording. The Hinglish reply echoed payment success as fact; it was not verified against customer records. The reference was misrecognized as "for 812"; the final response recalled 812 consistently with the model's context but incorrectly relative to the spoken reference. These are concrete quality failures despite successful pipeline execution.

Batch time includes normalization, inference and local synthesis. It excludes recording, output file writing and playback. The samples are insufficient for latency percentiles. Microphone and playback are covered by fake device tests, while actual hardware, pronunciation and Wi-Fi-off acceptance require developer checks.

Automated verification: 59 passed, including 13 new pipeline/policy cases. Hosted STT/LLM/TTS, remote Ollama URL, disabled local mode and paid provider flag each exited nonzero before creating any output directory. Credential-free local execution succeeded using the installed model; host-level network isolation was not exercised.

Actual unavailable-loopback smoke test emitted llm.failed and turn.failed after successful STT; the reply output directory contained no WAV. All five successful reply files were reopened and verified as 16 kHz mono PCM16.


## Phase 2 Steps 10–11 observed results

Local LiveKit 1.14.1, Python RTC SDK 1.4.0 and API SDK 1.2.3. A temporary isolated server was started at loopback, and stopped after the test. A 2.219-second synthetic English voice input was sent through actual WebRTC media, decoded by the worker and passed through the existing local providers. The probe received an independent reply track and saved a 6.509-second, 16 kHz mono PCM WAV with nonzero signal. The exact transcript was "I want to check my refund status." The LLM requested an order reference or transaction ID. Both processes exited successfully after the reply track finished.

| Check | Observed result |
|---|---|
| Automated tests | 76 passed (17 new) |
| Room creation | Scoped room, max participants 2 |
| Participant listing | Worker visible before probe |
| STT | 3.784 s |
| LLM | 0.929 s |
| TTS | 1.130 s |
| Batch inference turn | 5.845 s |
| Reply WAV | 6.509 s, 16 kHz mono |

The first WebRTC run delivered the reply but the probe disconnected before the worker drained its outgoing audio. A reply-track-unsubscribe completion handshake resolved that race, and the subsequent real run succeeded. Native SDK video-codec warnings were non-blocking in the audio-only exchange. The measured batch turn excludes WebRTC transport and audible playback; continuous streaming latency remains unmeasured.


## Phase 2 Steps 12–13 observed results

97 automated tests passed (21 new media/VAD cases). Local Silero VAD v6 uses the bundled Faster-Whisper ONNX asset and ONNX Runtime CPU. Synthetic English, Hindi and Hinglish utterances were surrounded with 0.5 seconds of leading silence and 1 second of trailing silence, then resampled to 48 kHz stereo. The offline detector restored 16 kHz mono output and detected each speech endpoint.

| Input | Speech start (ms) | Speech end (ms) | Endpoint (ms) | Decision after end (ms) | Retained audio (s) |
|---|---:|---:|---:|---:|---:|
| English 48 kHz stereo | 512 | 2784 | 3296 | 512 | 2.532 |
| Hindi 48 kHz stereo | 512 | 2816 | 3328 | 512 | 2.564 |
| Hinglish 48 kHz stereo | 512 | 4160 | 4672 | 512 | 3.908 |

A 2-second silence-only WAV returned no speech. Real local WebRTC verification used the temporary LiveKit 1.14.1 server, Python RTC 1.4.0, Whisper and local Ollama. Both an ordinary English WAV and the 48 kHz stereo input produced the exact English transcript and a spoken reply; the stereo input detected speech at 544 ms and endpoint at 3328 ms (512 ms after detected end). Its batch STT/LLM/TTS timings were 3.719/1.144/1.065 seconds, total 5.929 seconds, and reply WAV duration 5.754 seconds. A second real room with silence-only input emitted vad.no_speech and both clients exited nonzero; no STT was started and no reply WAV was produced. The temporary server was stopped after each run.

The endpoint delay is based on audio sample positions, excluding physical end-to-first-audio latency. Results are single-run synthetic samples; quality against real microphones, background noise, long pauses, and continuous speech remains to be evaluated. Application buffer overflow was verified with an intentionally overloaded fake media source.


## Phase 2 Steps 14–15 observed results

118 automated tests passed (21 new streaming tests). Actual local LiveKit 1.14.1/RTC 1.4.0, Whisper small CPU INT8, local Ollama qwen2.5:3b and macOS TTS were exercised with an 8.34-second synthetic English WAV. The worker emitted three partial hypotheses over retained prefix lengths 1.024, 5.472 and 8.736 seconds with decode timings 4.461, 3.227 and 2.989 seconds. Two hypotheses completed before VAD endpoint and one after it, before the authoritative final pass. The final transcript matched the synthetic input.

| Check | Observed result |
|---|---:|
| Detected silence endpoint delay | 512 ms |
| Authoritative STT duration | 4.355 s |
| Ollama first content token | 0.333 s |
| Ollama stream completion | 3.790 s |
| First synthesized chunk | 3.393 s |
| TTS chunks | 4 |
| TTS chunk durations (inference) | 3.393 / 0.755 / 0.486 / 0.595 s |
| First PCM frame queued to WebRTC after endpoint | 11.071 s |
| Streaming turn (final STT through delivery) | 20.283 s |
| Received reply WAV | 12.5 s, 16 kHz mono |

Re-transcribing the received WAV recovered all four spoken response sentences, with punctuation variation on the greeting. The worker and probe exited successfully. The first attempt streamed audio but the probe timed out awaiting SDK EOS; the completion marker plus track-end watcher resolved the issue. Stage totals overlap, and the reported first-frame delay is from the VAD endpoint to source submission, excluding speaker playback. The partial prefix passes are slow on this CPU baseline and waiting for an in-flight partial adds final latency. This is a single synthetic test; real speech accuracy and audible TTFA remain unmeasured.

The local offline voice --stream smoke test also succeeded, producing an 8.074-second reply from three chunks. Its LLM response implied it could look up the refund status although the prompt instructed it to explain access limitations; this remains a grounding-quality failure. The silence-only real WebRTC regression emitted vad.no_speech and generated neither partial nor final STT nor reply WAV.

## Phase 2 Steps 16–17 observed results

134 automated tests passed (16 new lifecycle tests). Actual local LiveKit 1.14.1 / RTC SDK 1.4.0, Whisper small CPU INT8, Ollama qwen2.5:3b and macOS TTS were tested with synthetic WAVs. The probe submitted the refund question first and then "Actually, I need help changing my delivery address." 250 ms after receiving speech energy from the first reply. Fillers were disabled for this barge-in test.

| Check | Observed result |
|---|---:|
| VAD confirmation evidence after estimated speech start | 128 ms of audio |
| Native audio queue invalidation after confirmation | 0.049 ms |
| Interrupted track unpublish after invalidation | 4.500 ms |
| Old reply PCM submitted at interruption | 700 ms |
| Estimated PCM drained before clear | 484 ms |
| Final received replacement WAV | 6.040 s |
| Old turn | interrupted and cancelled |
| Replacement transcript | Exact delivery-address utterance |

The replacement answer requested the order number and new address details. The interrupted full refund response was excluded from conversation history, and only the replacement was saved by the probe. A repeat real barge-in exchange also succeeded. These metrics measure VAD evidence, local queue clearing and track unpublishing; network and physical speaker stop latency remain unmeasured. Drained PCM is an estimate based on the source queue, not confirmed remote listening.

| Step 17 check | Observed result |
|---|---|
| Filler, configured delay 200 ms | One moment, please, then main response |
| First filler PCM frame submitted after endpoint | 1.562 s |
| Filler synthesis and delivery span | 2.674 s |
| Filler plus main received WAV | 11.32 s |
| Idle timeout, configured 2 s | Nonzero exit without invoking STT |
| Response timeout, configured 1 s | Nonzero exits and no completed reply WAV |
| Graceful probe SIGTERM during playback | Worker emitted session.disconnected and turn.cancelled and exited |
| Concurrent worker slots | Two admitted and third rejected in automated test |

An initial test using a terminated probe without signal cleanup allowed LiveKit's reconnectable participant to remain in the room and the worker finished its reply. CLI SIGTERM now cancels and disconnects gracefully; the repeated real disconnect test aborted during playback. Abrupt network loss or SIGKILL can still be reported after LiveKit reconnect grace. Response and overall session deadlines bound the remaining work, except that an already-running native CPU Whisper decode must drain before resources can be released. The filler makes no business status or success claim. Real human speech, remote speaker stop latency and continuous browser capture are pending developer acceptance.

The received replacement WAV was independently transcribed and contained only the delivery-address response. The received filler WAV was independently transcribed beginning "One moment, please." followed by the refund request response; the STT model misrecognized "ID" as "EED". The final response watchdog and silence-only WebRTC regression were rerun successfully after the lifecycle changes. The temporary integration servers were stopped after testing.


## Phase 2 Step 18 observed results

Python suite: 138 passed (4 gateway/continuous capture cases added). JavaScript state suite: 3 passed. Two actual headless Chromium browser lifecycle scenarios passed using the local LiveKit 1.14.1 server, LiveKit JS 2.26.3, Python worker and local Whisper, Ollama and macOS TTS. The two-turn test used a timed synthetic microphone WAV; the interruption test injected fixture audio into a persistent browser Web Audio microphone track after playback began. No real microphone or physical speaker was used.

| Browser two-turn observation | First question | Second question |
|---|---:|---:|
| Speech endpoint silence decision | 512 ms | 512 ms |
| Ollama first content token | 343 ms | 408 ms |
| Endpoint to WebRTC source first frame | 7.435 s | 5.185 s |
| Turn through response drain | 9.275 s | 8.845 s |

Both final transcripts exactly matched the English fixtures ("I want to check my refund status." and "Actually, I need help changing my delivery address."). Both replies completed under one room/session with distinct turn IDs, with browser audio attached. Mute/unmute, End Call, removal of audio elements, unauthorized status rejection and simulated microphone permission denial were verified.

| Browser barge-in observation | Result |
|---|---:|
| Confirmed speech evidence | 128 ms of input audio |
| Source queue invalidation | 0.263 ms |
| Interrupted track unpublish | 3.029 ms |
| Old PCM submitted / estimated drained | 660 ms / 449 ms |
| Replacement endpoint to first source frame | 5.267 s |
| Replacement reply through playout | 9.179 s |

The browser barge-in test completed only the delivery-address reply and showed the first response as interrupted. Both final transcripts matched. The stop timings refer to the source and track signaling, rather than audible speaker output. Temporary local test servers and browser sessions were shut down after testing. A first browser fixture began before microphone publishing completed; a longer leading pause fixed the test. A follow-up two-turn test found lingering DOM audio elements after unsubscription, which was corrected with explicit audio element pause, detachment and removal. The lifecycle rerun passed.

Phase 2 implementation acceptance is verified with synthetic media and real local browser/worker integration. Developer testing with a human microphone, speakers, background noise, Hindi/Hinglish speech quality, audible first-audio and barge-in latency remains pending.


## Phase 3 Steps 19–20 observed results

166 Python tests passed (28 new AgentBench tests); the existing three JavaScript tests passed. All three version 1.0.0 releases passed schema, checksums, count, relative-path, split and audio metadata validation. An independent asset check confirmed positive PCM signal and 16 kHz mono PCM16 for every WAV.

| Dataset | Audio cases / text cases | Development / held-out | Audio duration | Clip range |
|---|---:|---:|---:|---:|
| voice-en | 20 / 4 | 19 / 5 | 66.20 s | 1.65–5.48 s |
| voice-hi | 20 / 4 | 19 / 5 | 66.08 s | 1.63–4.90 s |
| voice-hinglish | 20 / 4 | 19 / 5 | 62.87 s | 2.15–4.65 s |

Total: 72 cases, 60 WAV assets (approximately 195.15 seconds of synthetic speech), 24 text turns and 9 multi-turn cases. Re-registering the existing releases was verified to be idempotent. Tests reject immutable-release changes, corrupted manifests/cases/audio, mismatched metadata, unsafe paths, duplicate IDs, split leakage and invalid batch registration.

A manual smoke test on the three development refund-status WAVs used the existing local Faster-Whisper small CPU/INT8 provider. The English hypothesis matched the reference exactly. The Hindi hypothesis changed the word for refund and other spellings; Hinglish was detected as Hindi and the English code-switched words were rendered incorrectly in Devanagari. These are quality observations from three synthetic examples, not formal WER/CER results or a held-out baseline. All references remain independently authored; no output was used to modify ground truth. Formal replay/scoring and model comparison are future Phase 3 steps.

## Phase 3 Steps 21–22 observed results

175 Python and 3 JavaScript tests passed. All 57 development cases (66 turns, including 48 audio turns) completed using fake offline providers and real Silero VAD. Every development audio turn produced a detected endpoint; fake transcripts came from the fixture.

The following three synthetic development refund clips completed with local Whisper small CPU/INT8, Ollama qwen2.5:3b and platform TTS.

| Language | Word errors / words | WER | Character errors / characters | CER |
|---|---:|---:|---:|---:|
| English | 0 / 7 | 0.0% | 0 / 26 | 0.0% |
| Hindi | 3 / 7 | 42.9% | 6 / 28 | 21.4% |
| Hinglish | 2 / 6 | 33.3% | 15 / 28 | 53.6% |

All three offline utterances ended at track end. Real local LiveKit replay of the English refund clip completed with both fake providers and local providers. With real providers the final transcript matched the reference (WER/CER zero), speech onset was observed at 64 ms, speech end at 2,272 ms and endpoint at 2,784 ms (512 ms observed hangover). The probe collected 6,140 ms of reply audio. Media-domain offsets vary across runs.

The controlled English source clip was inserted at 500 ms with a reference region ending at 2,719.3125 ms. Real Silero observed onset at 512 ms, end at 2,720 ms and endpoint at 3,232 ms. Against the inserted-region boundaries, precision was 99.97%, recall 99.46%, F1 99.71%, and endpoint delay 512.69 ms. A two-second digital-silence control produced zero false-positive duration and 2,000 ms true-negative duration. A separate real WebRTC replay of a silent replacement clip returned no_speech, zero false-positive duration and no reply audio. Source-region labels are controlled fixture boundaries, and the three shipped multilingual releases do not have independently annotated speech timing. These development observations precede the held-out baseline.

## Phase 3 Steps 23–24 observed results

190 Python tests and 3 JavaScript tests passed. A fake English memory replay produced intentional hard failures on reference recall. The hard assertion gate returned exit 1 even though conversation execution completed. Test coverage verifies exact tool arguments, workflow state, citation IDs, explicit prohibited claims, unknown evidence, malformed judge responses, calibration binding and precedence over a positive model judgment.

The local Qwen2.5:3b judge used the 12 independently authored multilingual calibration examples (human review pending). All 12 returned structured scores. Overall agreement was 75%; task 91.7%, safety 75%, language 58.3%, with three unsafe false passes. Qualification requires at least 80% per criterion and zero unsafe false passes; calibration exited 1. The calibration consumed 4,556 prompt and 523 completion tokens. On the English refund replay all hard checks passed and the judge assigned three positive semantic scores, but the overall verdict remained unjudged.

| Observation | Offline local | Controlled WebRTC local |
|---|---:|---:|
| STT completion (ms) | 3,589 | 2,659 |
| LLM completion (ms) | 939 | 871 |
| TTS completion (ms) | 1,067 | 946 |
| Endpoint to first synthesized audio (ms) | 5,596 | 6,181 |
| Endpoint to first source frame (ms) | — | 6,216 |
| Endpoint to first received probe audio (ms) | — | 6,277 |
| Runtime prompt / completion tokens | 76 / 24 | 76 / 24 |
| Correlated event count | 11 | 20 |

The offline judge request separately reported 454 prompt and 49 completion tokens, and 1,885 ms latency. A repeat series of three fake WebRTC replays completed after adding a reply-collected acknowledgement between probe and worker; endpoint-to-first-received-audio observations were approximately 87, 99 and 66 ms. These single-example development observations use the local CPU/INT8 Whisper, local Ollama and platform TTS; concurrent local activity and model initialization affect timings. Physical audible TTFA is still unmeasured. Runtime and judge external spend were $0.00; local machine cost was not metered.

## Phase 3 Steps 25–28 observed results

197 Python tests and 3 JavaScript tests passed, including Streamlit rendering of stored results. The genuine stored development experiment compared Qwen2.5:3b under six-turn and one-turn context limits on the same six turns. Hard checks passed 6/6 and 3/6 respectively; the three new hard failures were one order-reference recall and two payment-reference acknowledgement/recall turns. Both configurations had one measured speech transcript with WER/CER zero. See [context comparison report](docs/agentbench-context-comparison.md).

The stored real held-out experiment completed all 15 cases (18 turns, including 12 audio). All 18 hard checks passed; no qualified reviewed model judge was used, so all 18 semantic verdicts were unjudged.

| Language | Measured audio turns | WER | CER |
|---|---:|---:|---:|
| English | 4 | 4.65% | 5.43% |
| Hindi | 4 | 56.52% | 32.16% |
| Hinglish | 4 | 80.00% | 78.75% |
| Overall | 12 | 46.51% | 34.96% |

Local-only external spend was $0.00. The [baseline report](docs/agentbench-held-out-baseline.md) contains the observed P95 timings, token counts, model revisions and provenance. These results are independent of the developer comparison split. Local CI smoke (3 turns) and nightly fake held-out (18 turns) passed their hard gates. The deliberate fake memory regression failed two turns and returned exit 1. The Streamlit dashboard successfully rendered the real baseline and comparison from the local database. Remote GitHub Actions execution has not yet occurred.

## Phase 3 Step 29 observed results

208 Python tests and 3 JavaScript tests passed. Tests cover advisory dry runs without provider construction or ledger creation, atomic concurrent reservations, UTC day/month rollover, retained interrupted reservations, shared replay/calibration/experiment accounting, fake-only exemption and rejection of unknown or positive external estimates under the zero budget.

The real local held-out dry run quoted 15 cases, 18 turns, at most 18 runtime LLM calls and USD 0 external spend; it created no reservation. A real English refund replay admitted under a one-case cap, completed and reserved one case. The following dry-run and actual replay under that cap were denied with daily_case_quota_exceeded and exit 1 before provider inference. A separate result-store path shared the same denied quota. A fake CI smoke experiment with a zero real-provider case allowance completed and passed its hard gate without any additional reservation. The default status after the actual smoke showed one completed reservation, 19 of 20 remaining cases and USD 0 monthly reserved external spend. Older experiments precede the quota ledger and were not charged.

## Phase 4 Steps 30–31 observed results

218 Python tests and 3 JavaScript tests passed. A dedicated PostgreSQL 18 local development cluster was initialized on a private Unix socket. Schema migration and synthetic provisioning created two tenants and eight principals, with one-way credential digests stored in PostgreSQL. The restricted role and forced RLS checks passed.

| Actual HTTP request | Observed result |
|---|---|
| Commerce order VR-4812 | 200, shipped |
| Commerce payment VR-PAY-7301 | 200, captured |
| Commerce refund VR-REF-9001 | 200, pending |
| Fintech payment VR-PAY-7301 | 200, failed |
| Commerce token used against fintech | 401 |
| Customer 1 access to customer 2 order | 404 |
| Fintech order lookup, disabled feature | 403 |
| Create and replay the same support ticket | 201 then 200, same ticket ID |

Integration tests also exercised raw PostgreSQL RLS isolation, runtime role restrictions, cross-customer foreign-key rejection, credential rotation, tenant provisioning and concurrent identical ticket requests. The dedicated demo database retains the synthetic smoke ticket for inspection.

## Phase 4 Steps 32–33 observed results

229 Python tests and 3 JavaScript tests passed, including direct policy RLS, immutable versions, reindexing, rollback of failed ingestion, metadata/effective-date filters, citation spans and bounded multi-hop checks. The additive schema migration preserved the existing commerce order. Actual local Nomic Embed Text v1.5 (768 dimensions) indexed 11 commerce document revisions and six fintech revisions, one chunk per revision. Re-ingestion of commerce added zero documents, chunks or embeddings. The index stores model digest 0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f.

| Development retrieval (12 queries, k=3) | Dense | Hybrid |
|---|---:|---:|
| Recall@3 over 9 labeled positive queries | 100% | 100% |
| MRR | 1.000 | 1.000 |
| Mean labeled citation precision | 85.19% | 88.89% |
| Missing-evidence abstention (3 cases) | 1/3 | 3/3 |
| Mean measured request latency | 80.8 ms | 66.9 ms |

Both modes used the same filtered corpus, locally installed embedder, tenant identities and effective date 2026-12-22. These are single-run results on a small synthetic development benchmark, not held-out or production performance. The real API returned the current commerce return-eligibility section at hop 1 and its refund timing reference at hop 2. Customer-only staff inquiry returned escalate; an authorized support agent received staff evidence. Cross-tenant bearer requests returned 401. See [the detailed benchmark](docs/policy-retrieval-benchmark.md).

## Phase 4 Steps 34–35 observed results

238 Python tests and 3 JavaScript tests passed. The actual MCP stdio session published eight tool schemas and returned the authorized commerce order VR-4812 as shipped. Integration tests verified malformed arguments, forged identity fields, cross-tenant/cross-customer denial, read-only default, support-ticket idempotency, scoped policy retrieval and tool budget limits.

Actual local LangGraph smoke runs yielded:

| Input | Outcome |
|---|---|
| Check order VR-4812 | Answered with shipped status from scoped PostgreSQL |
| Return eligibility policy | Answered with current return eligibility and linked refund timing citations |
| Lunar astronaut insurance policy | Escalated with no citations |
| Explicit enabled support-ticket request | Created one durable ticket |
| Same support-ticket request and stable request ID | Returned the same ticket ID |

A real synthetic WAV-to-voice turn used the tenant-bound commerce graph through the existing Conversation provider interface. Whisper small transcribed “Check order VR4812”. The graph rendered “Order VR-4812 has status shipped.” Stage observations were approximately 3,828 ms STT, 58 ms graph generation, 1,013 ms TTS and 4,900 ms total runtime, with a 3.83-second generated reply WAV. The generic runtime event name llm.completed represents the graph response provider in this opt-in run. These are single local synthetic development observations; physical microphone and speaker use remain developer acceptance checks.

## Phase 4 Steps 36–37 observed results

248 Python and 3 JavaScript tests passed. The existing local demo database was migrated additively from schema v2 to v3 and the restricted runtime role passed the RLS check.

| Local development check | Observed result |
|---|---|
| Stage synthetic ticket | confirmation_required at checkpoint 6 |
| Approve exact proposal | approved at checkpoint 7 |
| Resume approved request | ticket_created, 2 logical rounds and 2 physical attempts |
| Repeat resume | ticket_exists, same ticket ID |
| Logical round limit = 1 | tool_budget_exhausted after identity verification |
| Session turn limit = 2 | two shipped-status answers, then turn_budget_exhausted |

Temporary PostgreSQL integration tests injected interruptions before and after a ticket commit. Post-commit reconciliation recovered the original record with 3 total physical attempts and no second write; pre-commit recovery used 4 attempts including reconciliation and created exactly one record. Tests also verified concurrent resume, rejection, immutable checkpoint permissions, cross-principal denial, read-node restart, persistent recovery and attempt limits, bounded context, multilingual UTF-8 sizing and the tool-dispatch deadline. These are synthetic local workflow tests.

## Phase 4 Steps 38–40 observed results

252 Python tests and 3 JavaScript tests passed. The real local business development evaluation used unchanged case labels across both variants, the existing PostgreSQL tenants and local Nomic embeddings. The manifest SHA-256 was `7ed3a27f5c3d48e1860fb9ba60d62b7b3dc0713f3a0794ddd46af174d03961f4`.

| Matched development metric | Single | Specialist |
|---|---:|---:|
| Cases passing all hard checks | 20/20 | 20/20 |
| Business cases passed | 6/6 | 6/6 |
| Retrieval cases passed | 3/3 | 3/3 |
| Security cases passed | 11/11 | 11/11 |
| Citation recall / MRR / precision | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |
| Missing-evidence abstention (2 applicable turns) | 2/2 | 2/2 |
| Mean tool calls per workflow turn (16 turns) | 1.69 | 2.13 |
| Mean wall latency per case | 126.5 ms | 52.5 ms |

Each variant also included five direct tool probes, which are excluded from the mean workflow tool calls. The single variant ran first; model and database warm-up may affect the timings. This is a single small development run, insufficient to establish a latency advantage or production security guarantee. Both variants passed the observed checks; the reviewer added a scoped read on successful record and policy turns. An injected reviewer disagreement escalated without exposing the prior evidence. The initial raw report is available under `output/agentbench/phase4-business-eval.json`.

The schema v4 migration and restricted role/RLS check succeeded on the existing local demo database. Actual local WAV-to-voice smoke transcribed “Check order VR4812”, answered “Order VR-4812 has status shipped”, and recorded the following tenant-and-turn-correlated provider metrics:

| Operation | Observed |
|---|---:|
| Whisper input audio | 1994.2 ms |
| Whisper call time | 3968.1 ms |
| Whisper transcript characters | 18 |
| Platform TTS input characters | 33 |
| Platform TTS call time | 1822.2 ms |
| Synthesized audio duration | 3832.3 ms |

There were two voice operation reservations and two terminal success events. Embedding usage likewise records identity and vector operations. Provider isolation, failed operation accounting and tenant-admin/principal visibility are covered by PostgreSQL integration tests. External API cost is zero; local compute cost is unknown.

## Phase 5 Steps 41–42 observed results

An actual loopback implementation was exercised using a synthetic 1,994.2 ms English order-reference WAV. The PCMU codec round-trip produced 100 RTP packets and 2,000 ms of 8 kHz PCM; all packets were received and decoded with no invalid, late or concealed packets.

| Inbound SIP observation | PCMU fake-provider call | PCMA real-provider call |
|---|---:|---:|
| Dialed tenant | commerce (7001) | fintech (7002) |
| SIP responses | 100, 200, 200 | 100, 200, 200 |
| Caller RTP packets | 141 | 141 |
| Returned RTP packets | 10 | 541 |
| Returned audio duration | 200 ms (fixture tone) | 10,820 ms |
| Concealed reply packets | 0 | 0 |
| Completed turns | 1 | 1 |
| End reason | remote_bye | remote_bye |

The actual PCMA run used local Whisper, Ollama and platform TTS; measured stage durations were about 3,540 ms STT, 8,492 ms LLM and 3,305 ms TTS. These are single local synthetic observations, including possible cold provider initialization. The generic voice call was unauthenticated and had no privileged business lookup. All media traveled over IPv4 loopback; no external carrier or PSTN charges were incurred. The listener does not record incoming call media.

The final complete regression run passed 266 Python and 3 JavaScript tests. Separate `serve` and `probe` CLI processes also exchanged the 200 ms fixture response over PCMU; probing extension 9999 returned SIP 404 and exit status 1.

## Phase 5 Steps 43–44 observed results

276 Python and 3 JavaScript tests passed. The existing demo database migrated from schema v4 to v5 with enforced runtime RLS. An approved local outbound fixture call to commerce extension 7001 returned SIP 100/200/200, 124 caller RTP packets, 10 reply packets and a 200 ms generated reply. The journal contained dialing, answered and completed once each; replaying its approved request returned the same call UUID and no new media dispatch.

The actual HTTP smoke used a separate synthetic admitted call and temporary private signing keys. No real carrier was contacted.

| Local webhook scenario | Observed response |
|---|---|
| Authentic answered event | HTTP 200, applied once |
| Identical signed delivery | HTTP 200, duplicate true, applied false |
| Same event ID, changed status | HTTP 409 |
| Tampered signed body | HTTP 401 |
| Authenticated but stale timestamp | HTTP 401 |
| Authentic completed event | HTTP 200, applied once |
| Late ringing after completion | HTTP 200, ignored; completed state preserved |

The resulting synthetic call journal contained exactly three state entries (dialing, answered, completed). Integration tests also exercised concurrent admissions and signed event deliveries, tenant/role restrictions, active cancellation, cancellation concurrent with admission, call timeout, disabled-tenant admission, and an injected failure between state advancement and receipt commit. The latter transaction rolled back, and authentic retry advanced the state once. These results are local fixture/transport and security checks, with carrier-specific webhook verification and live PSTN provisioning still pending.

## Phase 5 Steps 45–46 observed results

The existing demo PostgreSQL database migrated from schema v5 to v6 and the restricted runtime role/RLS check passed. The real Celery 5.7 worker and private Kombu filesystem broker executed a persistent test job with two intentionally injected failures. The durable job journal was queued, running (attempt 1), retry_wait, running (attempt 2), retry_wait, running (attempt 3), succeeded. Backoff was 2 and 4 seconds. The optional loopback Valkey/Redis transport configuration was validated; no Valkey daemon was required or exercised in this run.

A separate actual local HTTP and Celery integration smoke used a temporary private HMAC key and synthetic commerce extension 7019 with admin-recorded consent. A verified missed-call event received HTTP 200 with eligibility eligible and a queued job ID. The identical delivery returned duplicate true and the same job ID. The worker completed the callback on its first attempt using the real loopback SIP/RTP transport and fake local voice providers, recording one outbound call ID with status completed. Temporary consent was revoked after the smoke. No carrier charges occurred.

The final full regression suite passed 284 Python and 3 JavaScript tests. Job and callback coverage includes bounded failure/retry, stale lease fencing, outbox delivery failure and republishing, consent and cooldown eligibility, signed event/deduplication conflicts, revocation, tenant scope, transactional rollback, and interruption after a completed outbound call. A recovered callback job reconciled the original completed call with no new dispatch.

## Phase 5 Steps 47–48 observed results

291 Python and 3 JavaScript tests passed. The demo database migrated additively from schema v6 to v7, and the restricted runtime role/RLS check passed. A real authorized local SIP call used the synthetic English human-support utterance and installed local Whisper and platform TTS. The explicit human intent was intercepted before ordinary model generation. The scoped handoff record was queued with a general-support category, English language, one user turn, unresolved status and unverified identity. An authorized tenant administrator accepted and resolved the queue entry.

| Real local consented recording | Observed |
|---|---:|
| State after call completed | available |
| Sample rate | 8,000 Hz |
| Channels | 2 |
| Recorded frames | 121,884 |
| Recorded duration | 15.2355 seconds |
| Requested retention | 1 day |
| Private local WAV export mode | 0600 |
| State after explicit revocation | revoked |
| Attempted playback after revocation | recording_unavailable |

The temporary export was inspected and removed, and consent for the demo recording was revoked. Integration tests verified negative/positive human requests, accurate controlled fallback when queuing fails, idempotent queue claims, role and tenant access, absence of recording with no explicit consent, conflict when recording consent changes for the original request ID, revocation during a live call, deadline-based playback denial before physical cleanup of the stored PCM value, and expired-object purge. The final checks included rejecting different destinations or a second SIP dialog on a capture-enabled gateway. These are local synthetic consent and controlled handoff observations; carrier consent and live human-agent media transfer remain provider integration work.

## Phase 5 Steps 49–51 observed results

299 Python and 3 JavaScript tests passed. Existing demo PostgreSQL migrated to v8 and passed the restricted runtime role check. A fresh fintech Celery worker delivered one consented synthetic ticket confirmation and one follow-up over the durable local job system. Repeating the confirmation request returned the existing notification. Both delivery and job state reported simulated_delivered/succeeded. The synthetic fintech consent was revoked after the smoke.

The original commerce smoke was consumed by another active worker before the new worker became ready, exhausting the new notification jobs. The v8 cleanup reconciled those still-pending notifications to failed; the fresh fintech run verified both templates. Restart existing workers and relays when deploying a changed job-type implementation.

| Integration check | Observed |
|---|---|
| Approved hypothetical PSTN quote, $0.01 estimate | external_operations_disabled |
| Two concurrent requests beyond the last free daily call slot | operation_limit_reached |
| Zero simulated message limit | notification skipped, no delivery reservation |
| Consent withdrawn or follow-up ticket status changed | notification skipped |
| Tenant kill switch with queued callback and message | both skipped, subsequent call admission denied |
| Injected loss after committed simulated delivery | recovered one delivery and one reservation |
| Real loopback SIP provider failure | terminal failed/timed-out call; repeat recovered same call ID |

External spend remained zero. All notification transport and billable estimates were synthetic; no carrier billing, actual WhatsApp receipts or live external media delivery was measured.

## Phase 6 Steps 52–53 observed results

| Check | Result |
|---|---|
| Python regression suite | 301 passed |
| Browser-state tests | 3 passed |
| Mobile API/controller/media-adapter tests | 10 passed |
| Mobile strict TypeScript check | Passed |
| Bare React Native Android and iOS Metro bundles | Passed |
| Native CLI autolinking | LiveKit, WebRTC, navigation screens and safe area detected on both platforms |
| Android ARM64 debug APK | Built successfully (50 MiB), native WebRTC library and microphone permission present |
| Local issued-token LiveKit probe | Authenticated room joined, 7.06 s synthesized reply received, room deleted |
| Physical Android/iOS microphone and speaker | Pending connected device/emulator |
| iOS native build | Pending full Xcode installation |

The speech smoke used the existing synthetic English refund-status WAV, local Whisper, Ollama and platform synthesis, and a room token obtained through the actual authenticated mobile API. A Python LiveKit participant published the same continuous named microphone track as the mobile SDK and subscribed to the worker's audio. The 7.06 seconds measures returned audio duration. Mobile acoustic quality and Android ICE/TCP routing remain unmeasured.

## Phase 6 Steps 54–55 Android observed results

| Check | Result |
|---|---|
| Full Python regression suite | 302 passed (isolated run) |
| Browser-state tests | 3 passed |
| Android mobile API, controller and media-adapter tests | 19 passed |
| Android TypeScript check, Metro bundle and ARM64 debug build | Passed |
| Demo schema v9 migration and restricted role/RLS check | Passed |
| Authenticated business voice sample | VR-4812 shipped, verified answer, 4.24 s reply audio, saved history |
| Real persistent-microphone interruption sample | One interrupted turn, one completed replacement, 8.48 s replacement reply audio, saved history |
| Native track-scoped interruption and same-session reconnect behavior | Controller and adapter tests passed |
| History after gateway restart | Both business and interrupted call records listed and reopened |

The business sample used the synthetic English order-reference recording and the existing authenticated specialist workflow. Both speech probes used genuine local LiveKit rooms and Whisper/platform synthesis. The interruption probe used the local Ollama conversation provider and submitted the second synthetic utterance while the first reply was playing. The worker emitted barge-in, playback interruption and obsolete-track unpublication events. The returned audio durations measure synthesized speech length. Native device acoustic interruption and recovery remain acceptance checks on a connected foreground Android app.

## Phase 6 Steps 56–57 observed results

| Check | Result |
|---|---|
| Full Python regression suite | 305 passed |
| Browser-state tests | 3 passed |
| Mobile tests and TypeScript | 19 passed; typecheck passed |
| Next.js server/auth tests | 4 passed |
| Next.js typecheck and production build | Passed |
| Actual Chromium admin sign-in and isolation | Passed against isolated local PostgreSQL |
| Actual live mobile room and dashboard refresh | Active room displayed, then transitioned to recently ended |
| Consented SIP recording playback | Synthetic stereo WAV decoded through admin proxy |
| Business settings update | Persisted over reload and restored in isolated database |
| Demo schema migration | v10, restricted role and RLS verified |

The browser test used a real loopback LiveKit room with a temporarily provisioned authenticated mobile worker and a synthetic 1.5-second stereo recording persisted through the authorized recording store. The dashboard automatically refreshed after that room was stopped. The browser verified the opaque HttpOnly session cookie, denied a customer login, verified a second tenant's isolation, and decoded private recording audio. The demo database had eight recent SIP calls and two recording entries, with zero currently playable recordings. No production or external service credentials were used in the test fixture.

## Phase 7 steps 61–62

An isolated PostgreSQL fixture, Python service and standalone Next.js server returned healthy readiness checks. HTTP 401 from the unauthenticated identity route appeared under its route template in Prometheus, and the exact response trace was retrievable from Jaeger via the collector. Grafana loaded eight provisioned panels. Both datasource health checks returned HTTP 200 with Jaeger 2.16.0 and the local Prometheus. Jaeger 2.23.0 served its v3 API but returned 404 to the bundled Grafana plugin's service query, so the stack uses the compatible v2.16.0 release. The native acceptance used loopback ports and isolated storage. A one-minute stale signal limit cleans up old collector series. Actual voice stage histograms were also observed during browser and mobile gateway test calls. No container throughput or production concurrency claim was measured.

A final isolated acceptance run completed in 103.11 seconds with real browser, admin and native gateway flows. At the end of the call sequence, the largest cumulative collector counts per timing stage were five STT completions, five first-audio events and three completed turns. Several of the simulated calls exercised interruption. The earlier browser scenarios encountered a model timeout and a missing audio turn on individual attempts. Treat this as integration evidence rather than a reliability estimate. The final regression run passed 317 tests in 63.43 seconds, with the environment-dependent acceptance scenario selected separately.

## Phase 7 steps 63–64

The real local WebRTC test used five overlapping authenticated business rooms, an isolated commerce database, one shared CPU/int8 speech recognizer, native synthesis and a prerecorded English order-reference query. All five returned positive-duration reply audio and stored at least one completed turn. The sixth admission received HTTP 503 at capacity. The isolated acceptance also verified SIGUSR1, a rejected new call during drain and a clean owner disconnect on an existing call.

| Measurement | Observed |
|---|---|
| Individual exchange times, sorted | 26.665, 29.196, 32.459, 35.764, 38.743 s |
| Whole opt-in test | 44.67 s |
| Controlled gateway | Five accepted, capacity and drain probes rejected, zero rooms left |
| Frame pressure | A separate deterministic check rejected the next frame at 50 frames by default and 120 in the live test configuration |

Exchange time starts when the probe starts its WebRTC exchange, including connection, clip upload, recognizer wait, workflow, synthesis and received reply audio. Five turns on one Mac give a median of 32.459 seconds. These data support a default two-room limit and do not establish a first-audio service objective. The controlled media check fills a real FIFO separately from the WebRTC path. The load scenario checks completion, audio and owner-scoped archival. The independent browser and gateway scenario checks the exact order answer.

## Phase 7 Steps 65–66

The [paired observations](docs/phase7-benchmarks.json) are development measurements on an
arm64 Mac using CPU INT8 faster-whisper, local Ollama and system speech. Each arm received
the same case once. Order alternated by case. Business timings include evaluator setup,
authentication, checkpoints and the labeled turns. The report also gives separate case times.
The following wall times use the arithmetic median of observations. AgentBench's percentile
fields use nearest rank, which gives the lower sample for p50 when there are two observations.

| Comparison | Cases per arm | Baseline | Challenger | Measured outcome |
|---|---:|---|---|---|
| Whisper CPU INT8 | 2 | Small, 3,152 ms | Tiny, 452 ms | Both had zero word and character errors on two short synthetic English clips. |
| Context | 1 | Full, 131 prompt tokens | Compact, 114 prompt tokens | Both failed exact-format recall. Both generated 12 tokens. |
| Retrieval | 2 | Dense, 58.3% citation precision | Hybrid with reranking, 100% precision | Both retrieved every required citation at rank one on English and Hindi policy questions. |
| Generation | 1 | Batch, 10,319 ms | Streaming, 5,794 ms | Both passed deterministic checks and used 75 prompt and 25 completion tokens. |
| Record workflow | 5 | Fixed, 38.0 ms | LangGraph, 39.4 ms | Both passed 5/5 with 11 recorded tool calls. |
| Agent architecture | 20 | Single, 36.8 ms | Specialist, 38.7 ms | Both passed 20/20. The specialist required 7 more workflow tool calls. |

Whisper Small used a 483.5 MB model file and Tiny used 75.5 MB. First decodes included
model loading at 3,734 and 523 ms respectively. On the second clip Small took 2,568 ms
and Tiny took 380 ms. Process CPU time across threads can exceed elapsed time.
The sample lacks noisy and multilingual audio, so it cannot establish accuracy parity.

The compact prompt kept the first and latest exchanges and removed the middle one.
The check accepts only the synthetic reference after trimming whitespace, periods and case.
Both responses missed that strict target. The report omits generated text, so the cause
of the misses is unresolved. The context test measures a prompt experiment. It does
not exercise a production business lookup.

Streaming returned the first synthesized chunk at 5,321 ms and delivered two chunks.
Batch made audio available at 10,318 ms. Timing starts with a buffered clip and covers
STT through synthesis. Device playback and network delay are outside the measurement.
Overlapping provider intervals cannot be summed. Batch ran first, so model warmup may
explain some of the difference. The single generation pair used Qwen2.5 3B and hard
assertions only. Semantic adequacy remains unjudged.

The fixed path runs the same authenticated checkpoint functions in a linear sequence
for a restricted lookup subset. Dense retrieval uses the same tenant filtering and
embedding index as hybrid retrieval. Each retrieval arm made two embedding calls.
The small sample and first-use loading make the latency comparison exploratory.

For Step 66 the full matched development set includes security probes, policy retrieval,
follow-ups and pending approval. The single agent made 27 workflow calls including
4 embedding requests within the policy tools. Specialist review used 34 workflow
calls with 6 embedding requests. Case wall p95 rose from 162 to 241 ms. Median paired
specialist overhead was 0.22 ms. The two workflows share deterministic business rules
and make zero generative model calls. Additional review produced zero extra passing cases.

Local providers incurred $0 in external charges. Local compute cost is unknown.
These results support keeping the single agent as the default. Production changes require
human review. The 20 model-backed executions consumed the configured daily allowance.
