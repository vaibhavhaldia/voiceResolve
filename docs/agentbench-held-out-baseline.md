# AgentBench experiment — local-held-out

- Experiment ID — `d6023b6474284ea29f35ae1a0cab605f`
- Created (UTC) — 2026-12-22T11:14:51.239780+00:00
- Split — held_out (all cases in selected releases)
- Adapter and providers — offline / local
- Expected turns per variant — 18
- Execution ledger — completed
- Hard regression gate — passed
- Git commit — `90dd9cc41a76f69329e7f1960f7757373397933d`
- Uncommitted changes at execution — True
- Source SHA-256 — `f02434d043cb944f0d96889046b35c14149bac9f25e8f91215bc77dc616168b5`
- Environment — Darwin arm64, Python 3.12.14

## Results

| Variant | Dataset | Turns | Hard passed | Hard failed | Semantic passed | Unjudged | Other verdicts | WER | CER | Audio samples | P95 wall ms (n) | USD external |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| local-baseline | voice-en | 6 | 6 | 0 | 0 | 6 | 0 | 4.65% | 5.43% | 4 | 6228 (6) | 0.00 |
| local-baseline | voice-hi | 6 | 6 | 0 | 0 | 6 | 0 | 56.52% | 32.16% | 4 | 11141 (6) | 0.00 |
| local-baseline | voice-hinglish | 6 | 6 | 0 | 0 | 6 | 0 | 80.00% | 78.75% | 4 | 31371 (6) | 0.00 |
| local-baseline | all | 18 | 18 | 0 | 0 | 18 | 0 | 46.51% | 34.96% | 12 | 31371 (18) | 0.00 |

WER/CER are micro-averaged over available real-provider transcripts. Fake-provider transcripts are scripted and quality rates are omitted. P95 uses the nearest-rank calculation. Semantic unjudged results remain unresolved. Local machine cost and physical audible latency are unmeasured.

## Configuration and model revisions

- **local-baseline** — overrides `{}`.
- local-baseline/voice-en@1.0.0 — STT small (revision 536b0662742c02347bc0e980a01041f333bce120), LLM qwen2.5:3b (digest 357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b), TTS ['Rishi', 'Lekha']; manifest `cc7756c8b8cd3fe78b17f008b79faca7bd125ff155fa9bbcee83cfc44cd04372`, prompt `eba6d0c33fc4876fe7c62dddad5a8d3b91d0627c5c20b76f1f0fa5684e786a25`.
- local-baseline/voice-hi@1.0.0 — STT small (revision 536b0662742c02347bc0e980a01041f333bce120), LLM qwen2.5:3b (digest 357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b), TTS ['Rishi', 'Lekha']; manifest `5cae42117d5b1160f685d66841569711d1d64ec4496fbd24a34a5ab914f0e719`, prompt `eba6d0c33fc4876fe7c62dddad5a8d3b91d0627c5c20b76f1f0fa5684e786a25`.
- local-baseline/voice-hinglish@1.0.0 — STT small (revision 536b0662742c02347bc0e980a01041f333bce120), LLM qwen2.5:3b (digest 357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b), TTS ['Rishi', 'Lekha']; manifest `2ddf165addcc3549954457548b8f9d625c102bc3b5f4aaebcde954428516c196`, prompt `eba6d0c33fc4876fe7c62dddad5a8d3b91d0627c5c20b76f1f0fa5684e786a25`.

## Usage and latency

| Variant / dataset | Runtime prompt / completion tokens | Judge prompt / completion tokens | Endpoint to synthesized audio P95 ms (n) | Endpoint to received audio P95 ms (n) |
|---|---:|---:|---:|---:|
| local-baseline / voice-en | 529 / 198 | None / None | 6022 (4) | — |
| local-baseline / voice-hi | 799 / 793 | None / None | 11126 (4) | — |
| local-baseline / voice-hinglish | 696 / 495 | None / None | 31327 (4) | — |
| local-baseline / all | 2024 / 1486 | None / None | 31327 (12) | — |

## Hard failures, unavailable results and case coverage

- No hard failures or unavailable checks in the selected hard-gate scope.
- voice-en@1.0.0 — 5/5 held_out cases, 6 turns.
- voice-hi@1.0.0 — 5/5 held_out cases, 6 turns.
- voice-hinglish@1.0.0 — 5/5 held_out cases, 6 turns.

Detailed turn results, assertion checks, model judge scores and event traces are retained in the local SQLite result store for this experiment ID.
