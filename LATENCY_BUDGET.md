# Latency budget

Blueprint page 14 defines final time-to-first-audio (TTFA) goals of P50 <= 1 s and P95 <= 2 s, and barge-in playback stop <= 300 ms. Phase 1 establishes batch inference baselines. All metrics remain unmeasured.

| Measurement | Boundary |
|---|---|
| STT | Normalized input submitted to final transcription |
| LLM | Request submitted to final reply; first token separately when streaming |
| TTS | Text submitted to first audio and completion separately |
| TTFA | User end-of-turn to first audible playback |
| Barge-in | User interruption detection to stale playback stop (Phase 2) |

Record cold and warm results. Streaming stages can overlap, so compute the actual critical path from timestamps.
