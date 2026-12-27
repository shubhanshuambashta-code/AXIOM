# AXIOM

Adaptive Evidence Retrieval Infrastructure for AI Agents. The local integration branch combines Member 1 discovery and ranking with Member 2 fetching and evidence extraction for `agent-search/1`.

## Run locally

Use Python 3.12. On Windows, run these from PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
New-Item -ItemType Directory -Force .cache | Out-Null
.\.venv\Scripts\python.exe -m pytest -q --basetemp .cache/pytest
.\.venv\Scripts\python.exe -m axiom.evaluate
.\.venv\Scripts\python.exe server.py --port 8787
```

If Python is absent from PATH, invoke your Python 3.12 executable by its full path to create the virtual environment. Use a real project URL or contact in the Wikimedia user agent.

Pytest uses the dedicated, ignored `.cache/pytest` directory for temporary test files. Pytest recreates that directory on each run.

Open [http://127.0.0.1:8787](http://127.0.0.1:8787) to use the AXIOM workspace. Ask a question to automatically find pages, read their sections, and see a short overview made from cited passages. Search checks the first two sections of the top three sources, then checks more sections and up to five sources total if it cannot find a match. The workspace shows the source used, other results, and the relevant outline below the overview. Use **Inspect a URL** to start from a known page or PDF. **Authorized site settings** accepts an authorized search endpoint and optional cookie or login details. The browser workspace does not save these inputs in browser storage. Use **Clear site settings** to remove them and clear displayed evidence.

AXIOM is a self-hosted web application and an HTTP retrieval API. The browser workspace is a client of that API. AI agents or scripts can call the same three endpoints directly. Start the server with `--provenance` to view snapshot hashes, retrieval times, and rendering details in **Source details**.

In a second terminal, use the shared app to discover a source, inspect its outline, and open a slice.

```powershell
$body = @{contract="agent-search/1";query="SQLite";role=$null;freshness=$null} | ConvertTo-Json
$found = Invoke-RestMethod http://127.0.0.1:8787/find -Method Post -ContentType application/json -Body $body
if (-not $found.results) { throw "The discovery provider returned no sources." }
$source = $found.results[0].url
$body = @{contract="agent-search/1";url=$source;query="SQLite"} | ConvertTo-Json
$inspected = Invoke-RestMethod http://127.0.0.1:8787/inspect -Method Post -ContentType application/json -Body $body
if (-not $inspected.outline) { throw "The source returned no evidence slices." }
$body = @{contract="agent-search/1";url=$source;slice_id=$inspected.outline[0].slice_id} | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8787/open -Method Post -ContentType application/json -Body $body
```

The development requirements include the integrated server and test dependencies. For runtime dependencies only, install `requirements.txt`. The shared app also serves `GET /health`. The optional standalone discovery demo is `python -m axiom.demo_find --user-agent "AXIOM/0.1 (your project URL or contact)"`; it serves `/find` alone.

Optional Playwright/Chromium rendering support (falls back cleanly to HTTP if absent):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-playwright.txt
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD/.cache/playwright"
.\.venv\Scripts\python.exe -m playwright install chromium
```

Feature flags can be toggled via CLI flags (`--no-playwright`, `--no-cache`, `--no-injection-guard`, `--no-token-budget`, `--no-scalpel`, `--provenance`, `--allow-loopback`) or environment variables (`AXIOM_ENABLE_PLAYWRIGHT`, `AXIOM_ENABLE_CACHE`, `AXIOM_ENABLE_INJECTION_GUARD`, `AXIOM_ENABLE_TOKEN_BUDGET`, `AXIOM_ENABLE_EVIDENCE_SCALPEL`, `AXIOM_ENABLE_PROVENANCE`, `AXIOM_ALLOW_LOOPBACK`, `AXIOM_RUN_ID`). Enable loopback fetching only for controlled local fixtures. Shared snapshots stay in memory, and all app responses use `Cache-Control: no-store`. Credentialed sources start with HTTP and require HTTPS outside the loopback test configuration. Chromium can reuse the resulting same-origin session for read-only rendering. See [Member 2 integration](docs/member1_integration.md).

## Use AXIOM from an AI client

Start AXIOM with `--provenance`, then open [Connect an AI client](http://127.0.0.1:8787/connect-ai). Install the optional adapter using `python -m pip install -r requirements-mcp.txt` in the AXIOM environment. Configure a local stdio MCP server in your AI client using the absolute path to the environment's Python executable and the absolute path to `axiom_mcp.py` as its first argument. For another local port, append `--api-url http://127.0.0.1:<port>`.

The client can call `axiom_research` for one automatic lookup that sends up to two short verbatim quotes per source for a maximum of three sources, with a source URL, section title, and slice ID for verification, or `axiom_find`, `axiom_inspect`, and `axiom_open` for step-by-step retrieval. Keep the AXIOM web server running while the AI client uses those tools. MCP tools accept public URLs or authorized sources reachable without a login. Use the workspace for credentialed browsing.

## Public workspace on Vercel

Deploy the repository with the FastAPI preset and Python 3.12. The public workspace uses the same local API routes and exposes stateless Streamable HTTP MCP at `/mcp`. Select **Connect an AI client** for the deployed URL. The hosted configuration serves public pages and text-layer PDFs. Credentialed fetching, Chromium rendering, and OCR are available in the local setup.

## Research coverage and evaluation

The MCP research tool opens the leading sources first. If it finds no usable evidence or cannot verify a recognized detail, it tries one focused search and checks deeper sections and additional sources. It checks deeper sections in parallel with focused discovery. For a missing OPPO year backed by a model-specific official launch announcement for a different year, it preserves the year as unverified and returns the announcement without a second search. It examines up to five distinct source URLs within a 27-second research budget, and returns cited quotes from at most three. For supported product-query patterns the response distinguishes matching details, unverified details, different launch years, and potential processor disagreement for an explicitly labeled variant.

For broader public search, optionally configure `AXIOM_BRAVE_SEARCH_API_KEY` in the local server environment. Public queries are sent to Brave only when configured. Leave it unset to use the existing provider set. Private site search stays on its existing adapter. Check the provider's usage and pricing before enabling it.

Run `python -m axiom.evaluate_research` to check a fixed set of four public questions. The report includes expected fact markers, verbatim citation checks, request failures, elapsed time, and heuristic token estimates for opened text and the compact response. Use `--case` to rerun one case or `--api-url` to use an existing AXIOM server as the retrieval backend. The evaluator does not call an AI model, so these estimates are not billed token counts. Live upstream access and content can change between runs.

## Authorized web extraction

Supply an authorized HTML or JSON search index as `source.search_url` on `/find`. Pass the result URL to `/inspect`, then send the same URL and the returned `slice_id` to `/open`. Use the same account for protected sources. With `--provenance`, `/open` returns the final source URL, snapshot and slice IDs, section path, fetch time, render mode, and a SHA-256 hash. For PDFs the hash covers the exact bytes received. For pages it covers the captured HTML or rendered DOM. Snapshots are in memory and slice IDs can change after a source update or a refetch.

HTML extraction preserves table headers and rows. Chart evidence uses source text such as SVG labels and descriptions, figure captions, and accessible canvas descriptions. Discussion extraction recognizes Schema.org comment and discussion-post markup and message entries in ARIA logs. Text-layer PDFs served as `application/pdf` are sliced by physical page. Extraction checks up to 100 pages within the response byte and text budgets. Inspect reports partial coverage when pages lack text. A document with no readable text returns an empty outline.

For image-only PDF pages, install `requirements-ocr.txt` and set `AXIOM_ENABLE_PDF_OCR=1`. The engine runs OCR locally for up to four textless pages per document within the request deadline. `/open` returns the original PDF hash and physical page locator alongside an OCR warning. Recognition can merge words or misread characters, so verify the transcription against the page.

Chromium is used for detected JavaScript shells. For protected pages it reuses an existing cookie or the session from AXIOM's same-origin HTTP form login. Protected browser requests are limited to GET and HEAD on the authorized origin. Sign-in flows that require browser interaction, cross-origin dependencies, WebSockets, and browser POST requests are outside this coverage.

With the OCR dependencies installed, set `AXIOM_ENABLE_CHART_OCR=1` to capture visible canvas charts and graphics inside figures. AXIOM transcribes printed labels and values from up to four candidates per page, applies screenshot size and time limits, and includes the capture's SHA-256 alongside the transcription. OCR does not infer values from bars or lines. Scanned pages beyond the optional OCR budget, encrypted PDFs, interactive loading, and messages outside the fetched view remain unsupported.

## Ranking and access

BM25 ranks candidate descriptions, titles and headings. Bounded adjustments favor matching titles, identifiers and software versions. Publication dates can inform recency and historical ranking when supplied. The outward `trust` value is an uncalibrated neutral 0.5, and `role` is accepted but unused in P0.

For OPPO and Apple iPhone model queries, AXIOM checks the manufacturer's public sitemaps for official specifications. It also finds indexed OPPO launch announcements and routes SQLite embedding questions to the project's official architecture and serverless documentation. It leaves the query's date to be verified against source evidence. Public discovery also uses the free MediaWiki Action API, plus Crossref for scholarly queries, GitHub for software repositories, PyPI for explicitly named Python releases, and the Federal Register for US rulemaking. Coverage for sources outside these indexes remains limited, including original corporate filings and many datasets. Requests with a benchmark search URL route to the shared site adapter. The demo returns `blocked` when that adapter is absent. Account data stays within the configured test-site adapter. The application has no telemetry exporter.

## Optional semantic and link retrieval

Install `requirements-semantic.txt` for the local CPU ONNX encoder. Place `onnx/model.onnx` (as `model.onnx`) and `tokenizer.json` from the pinned [BGE-small revision](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a) into `.cache/bge-small`. Start the server with `--model-dir .cache/bge-small`. Runtime loads local files and falls back to BM25 if the assets or runtime are unavailable.

Semantic ranking helps conceptual queries recover sources that use different words. The hybrid uses title overlap to decide how much to rely on keyword ranking. Exact identifier, version, freshness and historical queries retain their lexical ranking. Bounded link discovery is available through Member 2's optional callback. It starts on short result lists and comparison queries, with a four-request, two-hop limit.

To compare local ranking modes, run `python -m axiom.evaluate --model-dir .cache/bge-small`. Capture stdout to a JSON file and pass it as `--reference` on a subsequent run to check local quality regressions. Add `--live-user-agent` with a descriptive user agent and project URL or contact to run the separate live probes.

## Results and remaining integration

The local hardening branch starts from the merged PR #1. The corrected clean setup passed 81 tests and the official runner in local check mode against the three real endpoints for a public SQLite query. The [verification matrix](docs/completeness_review.md) lists which features were verified and where coverage ends. The extraction follow-up exercises all three endpoints against a controlled site, including real Chromium rendering and a cookie-protected PDF. A real authorized generated-site sample and official scored practice remain outstanding.

The [authorized site check](docs/member1_integration.md#authorized-site-check) exercises the same protected slice with and without the request's account. See the [integration audit](docs/integration_audit.md) for the expanded live discovery results.
