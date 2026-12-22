# Latency budget

Blueprint page 14 defines final time-to-first-audio (TTFA) goals of P50 <= 1 s and P95 <= 2 s, and barge-in playback stop <= 300 ms. Phase 1 establishes batch inference baselines. Batch STT, LLM, TTS and whole-turn timings are recorded in MEASUREMENTS.md. Audible TTFA, playback interruption and percentile targets remain unmeasured.

| Measurement | Boundary |
|---|---|
| STT | Normalized input submitted to final transcription |
| LLM | Request submitted to final reply; first token separately when streaming |
| TTS | Text submitted to first audio and completion separately |
| TTFA | User end-of-turn to first audible playback |
| Barge-in | User interruption detection to stale playback stop (Phase 2) |

Record cold and warm results. Streaming stages can overlap, so compute the actual critical path from timestamps.

Endpointing baseline (Step 13) uses 500 ms of detected quiet audio, evaluated in 32 ms Silero windows. Real synthetic WAV and WebRTC observations recorded 512 ms between estimated speech end and endpoint. This is a sample-domain hangover measurement, excluding transport delay, STT, LLM, TTS and audible playback.

Step 14/15 measurements distinguish partial-prefix inference time from the authoritative final STT pass, Ollama first content token from full completion, first synthesized chunk from total synthesis, and first frame queued to the WebRTC source from actual audible TTFA. The input is chunked Whisper ASR with prefix re-decoding; slower decodes may delay the final result. See MEASUREMENTS.md for the observed first-frame baseline.

Step 16: barge-in measurements distinguish audio-domain VAD confirmation, local source queue invalidation, track unpublish and actual remote audible stop. Only the first three have been observed in a synthetic WebRTC run; the 300 ms target refers to actual playback stop and requires browser/speaker measurement. Step 17 filler first-frame measurements must be distinguished from first meaningful response audio.
