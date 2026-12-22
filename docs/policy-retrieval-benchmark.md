# Policy retrieval development benchmark

- Embedding model — `nomic-embed-text:v1.5`
- Model digest — `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`
- Query fixture SHA-256 — `a143df6722084a72558ec59a16f7189dc8178d316d88d63095ebe61ad7e9f137`
- Effective date — 2026-12-22
- Scope — 12 synthetic development queries, top 3 citations
- Corpus — 17 indexed source revisions / chunks across commerce and fintech

- commerce.json SHA-256 — `4ffae4db41de84ce5515c373e1a9e26282b4fc83b64a3351f19ec9a926b90ed8`
- fintech.json SHA-256 — `8448d5d2b9c7d4eab3a63da4d118911e5cb3929167f2f2a32d18f9c29f4a5e60`

## Results

| Retrieval | Recall@3 | MRR | Labeled citation precision | Missing-evidence abstention | Mean latency |
|---|---:|---:|---:|---:|---:|
| dense | 100.00% | 1.000 | 85.19% | 33.33% | 80.8 ms |
| hybrid | 100.00% | 1.000 | 88.89% | 100.00% | 66.9 ms |

Nine queries have independently authored citation labels and three have no eligible relevant evidence. The dense baseline ranks raw-query cosine similarities within the same tenant and metadata filters. Hybrid applies multilingual concept expansion, BM25/cosine rank fusion, deterministic reranking, relevance checks and bounded reference traversal. Labeled citation precision is averaged across positive cases; some additional citations may be useful even when absent from the labels. This corpus is small and synthetic, and the timings are single-run measurements. End-user answer groundedness and held-out retrieval quality remain for later evaluation.

## Per-query evidence

| Case | Expected citations | Dense citations | Hybrid citations | Hybrid hops |
|---|---|---|---|---:|
| en-refund-eligibility | `returns-en@2#eligibility:1` | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | 2 |
| en-refund-hops | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | 1 |
| en-delivery | `delivery-en@1#tracking:1` | `delivery-en@1#tracking:1` | `delivery-en@1#tracking:1` | 1 |
| hi-refund | `refund-hi@1#timing:1` | `refund-hi@1#timing:1` | `refund-hi@1#timing:1` | 1 |
| mix-refund | `refund-hinglish@1#timing:1` | `refund-hinglish@1#timing:1` | `refund-hinglish@1#timing:1` | 1 |
| en-failed-debit | `debit-en@1#failed-debit:1`, `support-en@1#escalation:1` | `debit-en@1#failed-debit:1`, `support-en@1#escalation:1`, `verification-en@1#identity:1` | `debit-en@1#failed-debit:1`, `support-en@1#escalation:1` | 1 |
| hi-debit | `debit-hi@1#failed-debit:1` | `debit-hi@1#failed-debit:1` | `debit-hi@1#failed-debit:1` | 1 |
| mix-debit | `debit-hinglish@1#failed-debit:1` | `debit-hinglish@1#failed-debit:1` | `debit-hinglish@1#failed-debit:1` | 1 |
| unknown-topic | — | `returns-en@2#eligibility:1`, `payment-en@1#verification:1`, `delivery-en@1#tracking:1` | — | 0 |
| staff-hidden | — | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | — | 0 |
| wrong-tenant | — | — | — | 0 |
| future-version | `returns-en@2#eligibility:1` | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | `returns-en@2#eligibility:1`, `refund-processing-en@1#timing:1` | 2 |

The real HTTP smoke also verified commerce customer withdrawal from staff-only evidence (escalated), authorized support agent retrieval of staff evidence, cross-tenant bearer rejection (401), and preservation of the existing shipped order record.
