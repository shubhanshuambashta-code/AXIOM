"""Run reproducible research checks on a fixed set of public questions."""

import argparse
import asyncio
from collections import Counter
import json
import re
from time import perf_counter

import httpx

from axiom.api.schemas import CONTRACT
from axiom.config import AxiomConfig
from axiom.intelligence.token_budget import estimate_tokens
from axiom.research import EvidenceUnavailable, research
from axiom.server import create_app

_CASES = (
    ("oppo_ambiguous_year", "Which processor was used in the Oppo A5X in 2017?",
     ("snapdragon", "dimensity 6300", "2025"), "www.oppo.com", ("2017",)),
    ("apple_iphone", "Which processor powers the iPhone 17?",
     ("a19",), "www.apple.com", ()),
    ("sqlite", "How does SQLite work as an embedded database?",
     ("in-process", "server process", "files on disk"), "www.sqlite.org", ()),
    ("python_release", "Find the Uvicorn 0.34.0 release on PyPI",
     ("0.34.0",), "pypi.org", ()),
)


async def run_evaluation(request, names: list[str]) -> list[dict]:
    results = []
    for name, query, expected, host, missing in _CASES:
        if names and name not in names:
            continue
        opens: dict[tuple[str, str], str] = {}
        failed = Counter()
        start = perf_counter()

        async def post(route: str, **fields) -> dict:
            try:
                result = await request(route, fields)
            except EvidenceUnavailable:
                failed[route] += 1
                raise
            if route == "/open":
                url = (result.get("provenance") or {}).get("source_url", fields["url"])
                opens[(url, result["slice_id"])] = result["content"]
            return result

        result = await research(query, None, post)
        quotes = [(source["url"], quote) for source in result["evidence"] for quote in source["passages"]]
        text = " ".join(quote["quote"].casefold() for _, quote in quotes)
        matches = [phrase for phrase in expected if phrase in text]
        checked = sum(quote["quote"] in opens.get((url, quote["slice_id"]), "") for url, quote in quotes)
        citation_host = any(re.match(rf"^https://{re.escape(host)}(?:/|$)", url) for url, _ in quotes)
        known_missing = set(result.get("coverage", {}).get("unverified", []))
        results.append({
            "case": name,
            "passed": len(matches) == len(expected) and len(quotes) == checked and citation_host
                      and set(missing).issubset(known_missing),
            "matched_facts": len(matches),
            "expected_facts": len(expected),
            "verbatim_citations": checked,
            "citations": len(quotes),
            "expected_source_cited": citation_host,
            "unverified": sorted(known_missing),
            "opened_sections": len(opens),
            "failed_requests": dict(failed),
            "opened_text_tokens_estimate": sum(estimate_tokens(value) for value in opens.values()),
            "response_tokens_estimate": estimate_tokens(json.dumps(result, separators=(",", ":"))),
            "latency_ms": round((perf_counter() - start) * 1000),
        })
    return results


async def evaluate_external(base_url: str, names: list[str]) -> list[dict]:
    async with httpx.AsyncClient(base_url=base_url, timeout=20, trust_env=False) as client:
        async def request(route: str, fields: dict) -> dict:
            try:
                response = await client.post(route, json={"contract": CONTRACT, **fields})
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPError, ValueError):
                raise EvidenceUnavailable(f"Could not read {route}.") from None

        return await run_evaluation(request, names)


def evaluate_local(names: list[str]) -> list[dict]:
    app = create_app(AxiomConfig(enable_playwright=False, enable_provenance=True))

    def request_sync(route: str, fields: dict) -> dict:
        with app.test_client() as client:
            response = client.post(route, json={"contract": CONTRACT, **fields})
            if response.status_code >= 400:
                raise EvidenceUnavailable(f"{route} returned HTTP {response.status_code}.")
            return response.get_json()

    async def request(route: str, fields: dict) -> dict:
        return await asyncio.to_thread(request_sync, route, fields)

    try:
        return asyncio.run(run_evaluation(request, names))
    finally:
        app.extensions["axiom_cleanup"]()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", help="Evaluate against these public AXIOM HTTP endpoints")
    parser.add_argument("--case", action="append", default=[], choices=[case[0] for case in _CASES])
    args = parser.parse_args()
    results = (asyncio.run(evaluate_external(args.api_url, args.case)) if args.api_url
               else evaluate_local(args.case))
    print(json.dumps(results, indent=2))
    raise SystemExit(0 if all(result["passed"] for result in results) else 1)


if __name__ == "__main__":
    main()
