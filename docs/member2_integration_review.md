# Member 2 integration review

The original comparison used `feature/member1-retrieval` at `86582833b4de908cec7465e8338fc068048f0610` and `feature/member2-web` at `45288b5ee5978cfbcd1b170d11749973b7405433`. GitHub now confirms that [PR #1](https://github.com/shubhanshuambashta-code/AXIOM/pull/1) merged into `feature/member1-retrieval` at `9b62635523deaf0894f214f2ac16e49a8c81ca6a`. The merged tree includes both members' code and matched the tested Member 2 tree. The hardening follow-up is local on a separate branch based on that merge.

The two branch commits are `94d51b0`, which adds fetching, extraction, scoped caching and the integrated server, and `45288b5`, which adds browser fallback and updates the public discovery User-Agent. The branch changes 33 files.

| Area | Changed files |
|---|---|
| Documentation | `README.md`, `TASKS.md` |
| Server and API | `server.py`, `axiom/server.py`, `axiom/adapters.py`, `axiom/config.py`, `axiom/api/inspect.py`, `axiom/api/open.py`, `axiom/api/schemas.py` |
| Fetching | `axiom/browser/__init__.py`, `adaptive_fetcher.py`, `http_fetcher.py`, `playwright_fetcher.py`, `security.py` |
| Parsing and evidence | `axiom/extraction/__init__.py`, `document_parser.py`, `evidence_extractor.py`, `provenance.py`, `section_tree.py` |
| Screening and storage | `axiom/intelligence/__init__.py`, `injection_guard.py`, `token_budget.py`, `axiom/storage/__init__.py`, `cache.py` |
| Dependencies | `requirements.txt`, `requirements-member2.txt`, `requirements-playwright.txt` |
| Tests | `tests/test_member2_api.py`, `test_member2_cache.py`, `test_member2_extraction.py`, `test_member2_injection_budget.py`, `test_member2_security.py` |

## Integration results

The shared Flask app already registers Member 1's `/find` blueprint with the search and link callbacks. Member 2 owns `/inspect` and `/open`, which share the web pipeline and slice snapshots. The combined requirements installed in a clean virtual environment. The local integration branch incorporates both Member 1's unpublished privacy fixes and the two Member 2 commits with no conflicts. Both original branches were preserved.

The official runner used `MODE=check`, the shared `server.py`, and a public SQLite query. All three endpoint calls returned HTTP 200 and the runner printed `Engine smoke check passed.` HTTP fetching was enabled, with Playwright and optional link expansion disabled for that run. This used the real shared endpoints.

A separate controlled upstream accepted a search form query over loopback and returned a protected page. The shared app ranked it first, inspected it, opened the expected slice with the account, and blocked the unauthenticated open. Observed timings were 277.3 ms for find, 73.5 ms for inspect, 8.0 ms for authenticated open and 69.9 ms for unauthenticated open. The upstream and account were synthetic. No authorized generated-site sample was available.

The optional Playwright path also rendered a synthetic JavaScript page on loopback. The real `/inspect` returned an outline and the real `/open` returned the rendered evidence. This run observed the undocumented warning codes `js_rendered` and `js_escalation_reason`. The combined unit and integration suite passed 68 tests after the Member 1 fix.

## Findings in the published comparison

1. **Address validation is not enforced at connection time.** `axiom/browser/security.py` checks DNS before the HTTP client or browser resolves the name for its own connection. The browser checks its final destination after navigation as well. Require connection-time destination enforcement or an egress policy that blocks private and reserved networks for both transports, and test redirects and subresources with a controlled fixture. Keep browser fetching disabled for untrusted URLs until the boundary is verified.
2. **Credential scope differs by endpoint.** Member 1 rejects a login URL outside the search origin. The shared fetcher derives scope from the login URL when supplied, and `/inspect` and `/open` do not impose the matching-origin or no-store response checks that `/find` does. The cache persists raw and parsed authenticated bodies to disk by default. Require consistent origin policy and credential isolation, use `Cache-Control: no-store` for evidence responses, and define how protected snapshots are stored or excluded.
3. **The basic smoke check misses strict schema failures.** The benchmark specifies warning objects with `code` and `detail` and an enumerated set of codes. Member 2 can emit `message` and internal warning codes such as `truncated` and `js_rendered`. Timeout handlers send an undocumented `timeout` error code. `/inspect` also accepts a missing query even though the guide requires a string. Add full contract tests and normalize the response at the endpoint boundary.
4. **Generated-site compatibility remains partly unverified.** The adapter handles a JSON listing and GET-style HTML search, but its default JSON path ranks the returned rows without submitting the query, and it does not honor an HTML form's POST method. Validate against an authorized sample before relying on the adapter for scored runs.
5. **Privacy is separate from source secrets.** The changed-file scan flagged test fixtures only. The workspace and branch history were checked separately, with no private values recorded in this report. This review did not rewrite history.
6. **The dependency manifest excludes the patched parser.** `requirements-member2.txt` resolves `lxml` 5.4.0 and rules out the fix in 6.1.0. I tested `lxml` 6.2.1 and pip 26.3.1 in the isolated environment. All 68 tests passed and the installed-environment advisory audit reported no known vulnerabilities. The published dependency range is unchanged and still needs an update. [lxml advisory](https://osv.dev/vulnerability/PYSEC-2026-87)

The local Member 1 fix filters credentialed search results by the normalized search origin, including adapter-provided candidates. The regression test preserves a same-origin result and excludes a foreign-origin result. The Member 2 source files remain unchanged in the integration worktree.

## Local follow-up and PR readiness

- The fetch transport connects to a checked numeric address and preserves the original HTTP Host and TLS name. Every HTTP redirect goes through the same transport. Chromium has a disabled native network path and receives read-only resources through the checked transport. Browser resource redirects, service workers, WebSockets, and authenticated rendering are disabled.
- Credentialed fetches require same-origin HTTPS except for explicit loopback fixtures. Passwords and cookies stay in HTTP requests scoped to that origin, and pooled client cookies are excluded. A process-local key separates snapshot scopes. The shared cache is memory-only, retains at most 48 snapshots, and the Flask app sends `Cache-Control: no-store`.
- Public warnings use the documented `code` and `detail` fields and do not echo upstream diagnostic text. Both evidence endpoints use a supported timeout error code. Inspect requires a string query. Open enforces its byte budget using the serialized JSON size.
- The shared manifest requires `lxml>=6.1,<7`. The tests ran with 6.2.1. The installed baseline, development, and Playwright dependencies passed `pip check`, and the installed-environment advisory scan reported no known vulnerabilities.

## Post-merge verification

DNS lookups now have a request deadline and four concurrent worker slots. Framework-generated failures use the contract's error codes and omit exception details. The GET search adapter preserves repeated filters when adding the query field.

In a fresh environment on the post-merge branch, the targeted security and integration suite passed 37 tests in 1.79 seconds. The full suite passed 80 tests in 1.66 seconds. Compilation and `pip check` passed. The installed-dependency audit found no known vulnerabilities. In official `MODE=check`, all three real endpoints returned HTTP 200 for SQLite and the runner printed `Engine smoke check passed.`

| Public loopback query | Expected first result | Find | Inspect | Open |
|---|---|---:|---:|---:|
| SQLite | Yes | 682.9 ms | 1,507.5 ms | 11.5 ms |
| Turing machine | Yes | 481.3 ms | 1,785.9 ms | 11.4 ms |

Both queries returned ten candidates and nonempty evidence. These are individual live observations. On the controlled generated-style site, the account-scoped result ranked first, repeated search filters were preserved, the authorized slice opened, and the unauthenticated open was blocked. Find, inspect, authorized open, and unauthenticated open took 190.9, 45.9, 4.0, and 60.4 ms respectively. The anonymous JavaScript fixture rendered in 4,894.4 ms and opened in 6.3 ms.

**Recommendation: ready for local review before publishing the follow-up.** Broader generated-site validation still needs an authorized request with a protected source and evidence marker. The documented ignored sample path was empty. Credentialed JavaScript workflows and redirected browser assets are outside the supported scope. No official practice or final run was submitted. Use an independent network egress policy before exposing the app beyond the local benchmark environment. [Benchmark contract](https://hack.produck.dev/flame/benchmark#contract) · [OWASP fetch safety guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)
