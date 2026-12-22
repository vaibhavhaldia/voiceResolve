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
