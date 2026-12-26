# Member 2 integration

Register `axiom.api.find.create_find_blueprint(discovery)` on the Flask app. The blueprint accepts the official `agent-search/1` request and emits the official response. It has no dependency on the app factory, rendering, extraction or snapshot implementation.

Implement the callable `Discovery(query, *, search_url, account, deadline)` defined in `axiom.discovery`. The deadline is an absolute monotonic timestamp. The callable returns at most 60 normalized `Candidate` objects. Search URL and account are request-local. The blueprint drops account data for public discovery and requires any nonempty login URL to match the supplied search origin. The shared fetcher must use the exact supplied search target, discover how the site accepts queries, validate destinations and redirects, scope credentials to the authorized site, and honor the deadline. Account data must stay out of logs, cache keys and ranking text. Use an opaque access scope if caching authenticated results. Use a separate anonymous HTTP client for public sources. Responses from `/find` carry `Cache-Control: no-store`.

A candidate contains its URL, title, snippet, headings, confirmed publication date, optional versions and optional links. The publication date excludes crawl timestamps. Keep outgoing links as data for later use. Member 2 owns snapshots and slice identifiers. Member 1 can rank metadata before the full page is available.

Discovery should return an empty iterable when no sources match. A blocked search may raise `DiscoveryBlocked`. Transport errors and timeouts degrade to an empty result when no other provider can run. The callable must bound its own network work, including DNS, redirects and rendering. Treat document and search result text as untrusted data throughout.

The published contract specifies the optional search URL. The generated search interface's wire format still needs an authorized sample. The local contract tests use a discovery double for that interface.

## Optional hooks

`create_find_blueprint(discovery, semantic=ranker, follow_link=fetch_candidate)` accepts independently optional features. Supply a `SemanticRanker` only after constructing a local encoder. Account-scoped content bypasses the shared embedding cache.

`FollowLink(url, *, search_url, account, deadline)` returns a `Candidate` or `None`. The fetcher determines whether the supplied URL is permitted, handles redirects and access scope, and may raise `DiscoveryBlocked` to skip a link. The ranking path uses at most four requests and two hops per query. When an account is present, Member 1 dispatches link callbacks only for the search URL's origin. The fetcher must verify the scope before sending credentials on every request and redirect. The Flask integration test verifies dispatch through both callbacks, including the original test-site URL.

## Authorized site check

Ask the benchmark operator or authorized team member for a single generated test-site request, an expected source URL and a short text marker from an account-protected slice. Put these in a workspace file under the ignored `secrets/` directory. The sample is a JSON object with `find` containing the unchanged official request including its `account`, `expected_url` containing the expected protected page, and `expected_text` containing the protected marker. Provide `slice_title` when the target is outside the first slice.

```powershell
.\.venv\Scripts\python.exe -m axiom.verify_site --fixture secrets/authorized-site.json --port 8787
```

The probe sends only to the loopback server. It checks discovery of the expected same-origin source, inspects the page using the supplied account, and opens the same slice with and without the account. It prints timings, result count, rank and pass status. The test suite also simulates a protected slice appearing without the account and checks that the probe fails.

## Official local smoke check

Once all three endpoints are wired into the same local Flask app, download the published runner to the workspace and run its local check from Git Bash. Replace the engine command with the agreed Member 2 entry point and use a query with an accessible result and slice.

```bash
MODE=check ENGINE_CMD='./.venv/Scripts/python.exe server.py --port 8787' PORT=8787 QUERY='SQLite' bash run-benchmark.sh
```

Success requires the runner to print `Engine smoke check passed.` The command above is an integration template. The Member 1 demo serves only `/find`.

### Set up official practice for Syntax Rebels

The official practice preview shows prompt templates. The service supplies the private values during a run, and the official runner forwards the task's `source.search_url` and account to the engine over loopback. The published guide gives no standalone download for those generated-site credentials. For a separate `axiom.verify_site` run, request a reusable authorized sample from the organizer that includes the complete `find` request, an expected same-origin URL, and an expected evidence marker. Keep that fixture in the ignored `.cache` directory.

From Git Bash in this checkout, use the official runner and enter the registered participant details locally. Edit the runner path if it was downloaded elsewhere.

```bash
read -r -p 'Registered participant name: ' NAME
read -r -s -p 'Registered contact email: ' EMAIL
printf '\n'
MODE=practice TEAM_NAME='Syntax Rebels' NAME="$NAME" EMAIL="$EMAIL" ENGINE_NAME=AXIOM \
  AXIOM_ENABLE_CHART_OCR=1 AXIOM_ENABLE_PDF_OCR=1 \
  ENGINE_CMD='./.venv/Scripts/python.exe server.py --port 8787 --provenance' \
  bash ../../.cache/run-benchmark.sh
unset NAME EMAIL
```

Install the Playwright and OCR dependencies before using that configuration. The official runner starts a local engine and submits the scored practice run to the event service. Keep its resume handle and result URL private.

### Validate the runner setup without the shared app

The repository includes a test process with the real `/find` blueprint and deterministic `/inspect` and `/open` test routes. From Git Bash in the repository root, run the downloaded runner in check mode against that test process.

```bash
MODE=check PORT=18787 QUERY='AXIOM runner fixture' \
  ENGINE_CMD='exec env PYTHONPATH=. ./.venv/Scripts/python.exe tests/runner_fixture.py --port "$PORT"' \
  bash .cache/run-benchmark.sh
```

This fixture validates runner startup, loopback requests and the result-to-slice handoff. The production smoke check still requires Member 2's server. Start from their published branch in a separate integration checkout when it becomes available so both branches remain intact.
