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
