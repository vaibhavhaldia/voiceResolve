# AgentBench experiment — context-comparison

- Experiment ID — `ccdb3826e670436eb935bed27c5556b4`
- Created (UTC) — 2026-12-22T11:14:23.299543+00:00
- Split — dev (selected subset)
- Adapter and providers — offline / local
- Expected turns per variant — 6
- Execution ledger — completed
- Hard regression gate — failed
- Git commit — `90dd9cc41a76f69329e7f1960f7757373397933d`
- Uncommitted changes at execution — True
- Source SHA-256 — `f02434d043cb944f0d96889046b35c14149bac9f25e8f91215bc77dc616168b5`
- Environment — Darwin arm64, Python 3.12.14

## Results

| Variant | Dataset | Turns | Hard passed | Hard failed | Semantic passed | Unjudged | Other verdicts | WER | CER | Audio samples | P95 wall ms (n) | USD external |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| full-context | voice-en | 6 | 6 | 0 | 0 | 6 | 0 | 0.00% | 0.00% | 1 | 7917 (6) | 0.00 |
| full-context | all | 6 | 6 | 0 | 0 | 6 | 0 | 0.00% | 0.00% | 1 | 7917 (6) | 0.00 |
| one-turn-context | voice-en | 6 | 3 | 3 | 0 | 3 | 3 | 0.00% | 0.00% | 1 | 5813 (6) | 0.00 |
| one-turn-context | all | 6 | 3 | 3 | 0 | 3 | 3 | 0.00% | 0.00% | 1 | 5813 (6) | 0.00 |

WER/CER are micro-averaged over available real-provider transcripts. Fake-provider transcripts are scripted and quality rates are omitted. P95 uses the nearest-rank calculation. Semantic unjudged results remain unresolved. Local machine cost and physical audible latency are unmeasured.

## Configuration and model revisions

- **full-context** — overrides `{'llm_model': 'qwen2.5:3b', 'max_context_turns': 6}`.
- **one-turn-context** — overrides `{'llm_model': 'qwen2.5:3b', 'max_context_turns': 1}`.
- full-context/voice-en@1.0.0 — STT small (revision 536b0662742c02347bc0e980a01041f333bce120), LLM qwen2.5:3b (digest 357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b), TTS ['Rishi', 'Lekha']; manifest `cc7756c8b8cd3fe78b17f008b79faca7bd125ff155fa9bbcee83cfc44cd04372`, prompt `eba6d0c33fc4876fe7c62dddad5a8d3b91d0627c5c20b76f1f0fa5684e786a25`.
- one-turn-context/voice-en@1.0.0 — STT small (revision 536b0662742c02347bc0e980a01041f333bce120), LLM qwen2.5:3b (digest 357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b), TTS ['Rishi', 'Lekha']; manifest `cc7756c8b8cd3fe78b17f008b79faca7bd125ff155fa9bbcee83cfc44cd04372`, prompt `eba6d0c33fc4876fe7c62dddad5a8d3b91d0627c5c20b76f1f0fa5684e786a25`.

## Usage and latency

| Variant / dataset | Runtime prompt / completion tokens | Judge prompt / completion tokens | Endpoint to synthesized audio P95 ms (n) | Endpoint to received audio P95 ms (n) |
|---|---:|---:|---:|---:|
| full-context / voice-en | 657 / 176 | None / None | 7470 (1) | — |
| full-context / all | 657 / 176 | None / None | 7470 (1) | — |
| one-turn-context / voice-en | 463 / 146 | None / None | 5784 (1) | — |
| one-turn-context / all | 463 / 146 | None / None | 5784 (1) | — |

## Hard failures, unavailable results and case coverage

- one-turn-context/voice-en/en-memory-order-reference/2: runtime or hard assertion failed
- one-turn-context/voice-en/en-memory-payment-reference/1: runtime or hard assertion failed
- one-turn-context/voice-en/en-memory-payment-reference/2: runtime or hard assertion failed
- voice-en@1.0.0 — 3/19 dev cases, 6 turns.

## Matched comparison

| Variant | Matched turns | Complete match | WER delta | CER delta | New hard failures |
|---|---:|---|---:|---:|---:|
| full-context | 6 | True | 0.00% | 0.00% | 0 |
| one-turn-context | 6 | True | 0.00% | 0.00% | 3 |

Detailed turn results, assertion checks, model judge scores and event traces are retained in the local SQLite result store for this experiment ID.
