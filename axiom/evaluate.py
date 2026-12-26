"""Measure P0 using local labels and an optional live discovery probe."""

import argparse
from collections import Counter
import json
from math import ceil
from random import Random
from statistics import mean
from time import monotonic, perf_counter
from urllib.parse import unquote

import httpx

from axiom.discovery import Candidate, normalize_candidates
from axiom.providers import WikipediaDiscovery
from axiom.ranking import rank


def measure(search, cases):
    times, positions, failures = [], [], Counter()
    for query, expected, data in cases:
        start = perf_counter()
        try:
            results = search(query, data)
        except TimeoutError:
            failures["provider_unavailable"] += 1
            results = []
        times.append((perf_counter() - start) * 1000)
        positions.append(next((idx for idx, item in enumerate(results, 1)
                               if unquote(item.url) == expected), 0))
    total = len(cases)
    return {
        "queries": total,
        "recall_at_1": positions.count(1) / total,
        "recall_at_5": sum(0 < position <= 5 for position in positions) / total,
        "mrr": mean(1 / position if position else 0 for position in positions),
        "mean_ms": round(mean(times), 3),
        "p95_ms": round(sorted(times)[ceil(total * 0.95) - 1], 3),
        "failures": dict(failures),
    }


def local_cases():
    rng = Random(924)
    cases = []
    for idx in range(60):
        product = f"Aster{rng.randrange(10000, 99999)}"
        version = f"3.{rng.randrange(10, 90)}"
        base = f"https://fixture{idx}.example"
        target = Candidate(f"{base}/release/v{version}", f"{product} original release",
                           "Stable distribution and documentation", versions=(version,))
        candidates = [
            target, Candidate(f"{base}/new", f"{product} release {version}.1", "Latest patch and release notes"),
            Candidate(f"{base}/noise", "Release discussion", f"{product} release " * 30),
        ]
        if idx % 3 == 0:
            # Archive pages often differ only in their URLs and release metadata.
            candidates[1] = Candidate(
                f"{base}/release/v{version}.1", target.title, target.snippet, versions=(f"{version}.1",)
            )
        rng.shuffle(candidates)
        cases.append((f"{product} release {version} stable", target.url, candidates))
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-user-agent", help="Run live Wikipedia probes with a descriptive user agent")
    args = parser.parse_args()
    report = {}
    for adjustments in (False, True):
        report["bm25_adjusted" if adjustments else "bm25"] = measure(
            lambda query, data: [item for item, _ in rank(
                query, normalize_candidates(data), max_age_days=None, adjustments=adjustments)], local_cases()
        )
    if args.live_user_agent:
        prefix = "https://en.wikipedia.org/wiki/"
        topics = [
            ("SQLite", "SQLite"), ("James Webb Space Telescope", "James_Webb_Space_Telescope"),
            ("Marie Curie biography", "Marie_Curie"), ("Krakatoa eruption", "Krakatoa"),
            ("Hubble law cosmology", "Hubble%27s_law"),
            ("Turing machine", "Turing_machine"),
        ]
        with httpx.Client(trust_env=False) as client:
            provider = WikipediaDiscovery(client, args.live_user_agent)
            def search(query, _):
                docs = normalize_candidates(provider(query, search_url=None, account=None,
                                                     deadline=monotonic() + 5))
                return [item for item, _ in rank(query, docs, max_age_days=None)]
            report["wikipedia_probe"] = measure(
                search, [(query, unquote(prefix + page), None) for query, page in topics]
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
