# AXIOM

Adaptive Evidence Retrieval Infrastructure for AI Agents. This branch provides the Member 1 `POST /find` baseline for the official `agent-search/1` contract.

## Run locally

Use Python 3.12. On Windows, run these from PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m axiom.evaluate
.\.venv\Scripts\python.exe -m axiom.demo_find --user-agent "AXIOM/0.1 (your project URL or contact)"
```

If Python is absent from PATH, invoke your Python 3.12 executable by its full path to create the virtual environment. Use a real project URL or contact in the Wikimedia user agent.

In a second terminal, try the public discovery path.

```powershell
$body = @{contract="agent-search/1";query="SQLite";role=$null;freshness=$null} | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8787/find -Method Post -ContentType application/json -Body $body
```

The demo binds to localhost and serves `/find`. For integrated use, register its Flask blueprint and supply the shared discovery and fetching adapters. See [Member 2 integration](docs/member1_integration.md).

## Ranking and access

BM25 ranks candidate descriptions, titles and headings. Bounded adjustments favor matching titles, identifiers and software versions. Publication dates can inform recency and historical ranking when supplied. The outward `trust` value is an uncalibrated neutral 0.5, and `role` is accepted but unused in P0.

The free MediaWiki Action API searches English Wikipedia. That scope limits recall for primary documents such as official release notes and original filings. Requests with a benchmark search URL route to the shared site adapter. The demo returns `blocked` when that adapter is absent. Requests send account data only to the configured test-site adapter. The application has no telemetry exporter.

## Results and remaining integration

The [P0 evaluation report](docs/p0_results.md) gives the local and live discovery metrics. Official smoke and practice verification depend on an integrated server with `/inspect` and `/open`, plus a verified adapter for generated test sites. Follow the [current benchmark guide](https://hack.produck.dev/flame/benchmark) and [published runner](https://hack.produck.dev/flame/run-benchmark.sh) for those checks.
