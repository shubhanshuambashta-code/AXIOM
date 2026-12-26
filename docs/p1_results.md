# Member 1 P1 evaluation

The local suite passed 25 tests, including the response byte limit, model failure fallback, embedding cache isolation, version coverage, access-scoped routing and cycle prevention. The regression comparison passed against a reference generated from the same labeled local cases. All results below are local or public API observations.

| Evaluation | Queries | Recall@1 | Recall@5 | MRR | P95 latency |
|---|---:|---:|---:|---:|---:|
| Synthetic release queries, BM25 | 60 | 76.7% | 100% | 0.883 | 0.661 ms |
| Synthetic release queries, adjusted BM25 | 60 | 100% | 100% | 1.000 | 0.460 ms |
| Paraphrases, adjusted BM25 | 8 | 0% | 12.5% | 0.063 | 0.743 ms |
| Paraphrases, BGE-small | 8 | 75% | 100% | 0.875 | 97.08 ms |
| Paraphrases, equal-weight RRF | 8 | 12.5% | 100% | 0.563 | 78.47 ms |
| Paraphrases, adaptive hybrid | 8 | 75% | 100% | 0.875 | 76.78 ms |
| Live Wikipedia probes | 6 | 66.7% | 100% | 0.756 | 871 ms |
| Live specialist primary-source probes | 2 | 100% | 100% | 1.000 | 4,193 ms |

The ONNX encoder started in about 646 ms for this run. The adaptive rule was selected using these eight paraphrase cases, so they measure development performance. Exact and temporal requests bypass the semantic path. The first specialist probe run found neither labeled source in the top five. After changing Crossref's title lookup and weighting repository context, both ranked first in the repeated probe. Two observations provide a connectivity and routing check. Wider primary-source coverage, sustained provider availability and official scoring remain unmeasured.

The official smoke run requires the shared Flask app, `/inspect` and `/open`. The real generated-site search format remains unverified. See the [integration guide](member1_integration.md) for the check command and adapter requirements.
