# Member 1 P0 evaluation

Run `python -m pytest -q` and `python -m axiom.evaluate`. To include six live English Wikipedia queries, pass `--live-user-agent` with a descriptive identifier and contact or project URL. The output is JSON on stdout.

| Configuration | Queries | Recall@1 | Recall@5 | MRR | Mean | P95 | Provider failures |
|---|---:|---:|---:|---:|---:|---:|---:|
| Local BM25 | 60 | 76.7% | 100% | 0.883 | 0.534 ms | 0.830 ms | — |
| Local BM25 with adjustments | 60 | 100% | 100% | 1.000 | 0.523 ms | 0.892 ms | — |
| Live Wikipedia before exact title adjustment | 6 | 50.0% | 83.3% | 0.607 | 680 ms | 908 ms | 0 |
| Live Wikipedia with exact title adjustment | 6 | 66.7% | 100% | 0.756 | 602 ms | 754 ms | 0 |

The local cases have one labeled relevant source each. The 60 seeded examples vary the product, version, host and input order, with deliberately ambiguous release archive metadata in one third of cases. These cases measure ranking within a supplied candidate set. The live cases measure discovery plus ranking against one specified English Wikipedia article per query. The six-query timing comparison is observational and includes network time. P95 is the slowest of the six observations under the nearest-rank definition.

The official runner's smoke check covers all three endpoints. The integrated server, live generated-site adapter and official practice score are pending. No official score is inferred from these measurements.

## Official materials

The [kickoff slides](https://docs.google.com/presentation/d/1aR37AqNKKmAnGptlGjmcHnSGZ3tWTwsGsAEiMf3RNXQ/edit) describe eight practice tasks, 19 final tasks and a team pass. The [current guide](https://hack.produck.dev/flame/benchmark) lists 40 preview prompts and describes practice using public participant and team metadata. The actual final task count is unverified. Use the published runner and current guide for request shapes and execution.
