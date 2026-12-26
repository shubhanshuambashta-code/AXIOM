# Integration and public retrieval audit

The checked worktree is on `feature/member1-retrieval`. It contains the Member 1 blueprint. At verification time, the shared GitHub repository advertised no branches, so the shared server implementing `/inspect` and `/open` was unavailable. The generated-site access check also needs one authorized request and protected evidence marker. [Integration instructions](member1_integration.md)

The downloaded official runner in `MODE=check` returned `Engine smoke check passed.` All three loopback requests returned HTTP 200. This run used the actual Member 1 `/find` blueprint plus test routes for `/inspect` and `/open`. The shared-app smoke result is pending.

The clean baseline environment passed 33 tests. The existing semantic and lexical regression comparison passed with the local BGE model. The same-origin callback test verifies that a credentialed expansion skips foreign links and discards foreign-origin results. Redirect credential checks remain the shared fetcher's responsibility.

| Public evaluation | Queries | Recall@1 | Recall@5 | Mean | P95 |
|---|---:|---:|---:|---:|---:|
| Varied primary-source queries, Wikipedia only | 5 | 0% | 0% | 551 ms | 777 ms |
| Same queries, specialist routing enabled | 5 | 80% | 80% | 1,712 ms | 6,015 ms |

The five expected sources span a GitHub repository, a DOI, two specific PyPI releases and a Federal Register rule. No all-provider failures occurred in the rerun. A specialist can fail while Wikipedia still returns results, so this failure count does not measure uptime for individual providers. With five samples, P95 is the slowest probe. These sources are public and the audit is separate from official practice.

Direct Flask calls to `/find` returned HTTP 200 for the tested government, PyPI, repository and scholarly queries. The PyPI, Federal Register and repository calls ranked their expected sources first in 787 ms, 752 ms and 491 ms respectively. The scholarly call took 3,360 ms and ranked a survey first. The original paper was present in the provider results, so an exact-title regression test now covers that ranking issue. The varied live rerun still missed one expected source.

Sources: [Federal Register API](https://www.federalregister.gov/developers/documentation/api/v1), [PyPI JSON API](https://docs.pypi.org/api/json/).
