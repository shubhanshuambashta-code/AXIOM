# Member 2 integration review

The reviewed published branch was `feature/member2-web` at `45288b5ee5978cfbcd1b170d11749973b7405433`, based on `86582833b4de908cec7465e8338fc068048f0610`. GitHub advertised the branch, but the PR list was empty both through the connected account and the public API. The official PR number and target branch are unverified.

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

## Findings and disposition

1. **Address validation is not enforced at connection time.** `axiom/browser/security.py` checks DNS before the HTTP client or browser resolves the name for its own connection. The browser checks its final destination after navigation as well. Require connection-time destination enforcement or an egress policy that blocks private and reserved networks for both transports, and test redirects and subresources with a controlled fixture. Keep browser fetching disabled for untrusted URLs until the boundary is verified.
2. **Credential scope differs by endpoint.** Member 1 rejects a login URL outside the search origin. The shared fetcher derives scope from the login URL when supplied, and `/inspect` and `/open` do not impose the matching-origin or no-store response checks that `/find` does. The cache persists raw and parsed authenticated bodies to disk by default. Require consistent origin policy and credential isolation, use `Cache-Control: no-store` for evidence responses, and define how protected snapshots are stored or excluded.
3. **The basic smoke check misses strict schema failures.** The benchmark specifies warning objects with `code` and `detail` and an enumerated set of codes. Member 2 can emit `message` and internal warning codes such as `truncated` and `js_rendered`. Timeout handlers send an undocumented `timeout` error code. `/inspect` also accepts a missing query even though the guide requires a string. Add full contract tests and normalize the response at the endpoint boundary.
4. **Generated-site compatibility remains partly unverified.** The adapter handles a JSON listing and GET-style HTML search, but its default JSON path ranks the returned rows without submitting the query, and it does not honor an HTML form's POST method. Validate against an authorized sample before relying on the adapter for scored runs.
5. **Privacy is separate from source secrets.** The previously reported personal address was confined to legacy commit metadata and is absent from the reviewed branch ancestry and changed files. Both new Member 2 commits use non-no-reply author or committer metadata, which is a separate exposure. The changed file scan flagged test fixtures only. Confirm Member 2's preferred public identity for future commits. This review did not rewrite history.
6. **The dependency manifest excludes the patched parser.** `requirements-member2.txt` resolves `lxml` 5.4.0 and rules out the fix in 6.1.0. I tested `lxml` 6.2.1 and pip 26.3.1 in the isolated environment. All 68 tests passed and the installed-environment advisory audit reported no known vulnerabilities. The published dependency range is unchanged and still needs an update. [lxml advisory](https://osv.dev/vulnerability/PYSEC-2026-87)

The local Member 1 fix filters credentialed search results by the normalized search origin, including adapter-provided candidates. The regression test preserves a same-origin result and excludes a foreign-origin result. The Member 2 source files remain unchanged in the integration worktree.

**Recommendation: revise before merging.** The shared smoke test proves the basic handoff. The fetch boundary, credential policy, and strict response schema still need fixes and verification. [Benchmark contract](https://hack.produck.dev/flame/benchmark#contract) · [OWASP fetch safety guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)
