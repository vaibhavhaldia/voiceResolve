# ADR 0001 — Local-first modular voice engine

Status: Accepted for Phase 1  
Date: 2026-12-21

## Context

The blueprint requires a CPU-compatible baseline that evolves into streaming, evaluation, tenant-aware business support and multiple media channels.

## Decision

Use one modular Python package and injectable provider contracts. Use CPU/INT8 Faster-Whisper, loopback Ollama and platform TTS as initial candidates. Separate audio transport from orchestration and keep future business workflows outside per-frame processing. Fail startup on external providers or paid feature flags in Step 01. Introduce runtime provider enforcement in Step 09.

## Consequences

Development has no mandatory API billing and deterministic testing can use fakes. Local speech quality and model latency depend on hardware and installed voices. Transport, provider and policy choices can evolve through explicit contracts. A model download is a distinct setup operation and will be initiated explicitly.
