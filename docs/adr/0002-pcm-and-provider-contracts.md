# ADR 0002 — PCM and provider contracts

Status: Accepted for the Steps 02–04 batch implementation.

Transport-neutral immutable PCM16 audio carries sample rate and channel count. Audio normalization is an explicit conversion before STT. Asynchronous provider protocols and per-turn correlation identifiers allow the same transcription stage to run with fake and local model providers. The runtime records monotonic stage timings and failure types. Faster-Whisper loads lazily, uses CPU/INT8, resolves model files from local cache and requires a local tokenizer to prevent implicit remote retrieval. Batch inference is dispatched to a worker thread; cancelling the await does not stop native inference already running. Streaming, queue limits and native cancellation design follow in Phase 2.
