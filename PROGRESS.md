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
| 08 | CLI, timing and contract tests | 2 | Pending |
| 09 | Local-only mode and disabled external provider control | 1 | Pending |

Phase acceptance gates (blueprint page 6)
- [ ] Microphone and WAV produce spoken replies; multilingual utterances tested.
- [ ] Replaceable/fake providers and multi-turn context work.
- [ ] Timings and failures recorded.
- [ ] No external calls by default without credentials.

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
