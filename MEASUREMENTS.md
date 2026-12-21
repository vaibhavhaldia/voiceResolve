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
