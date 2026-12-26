"""Measure P0 using local labels and an optional live discovery probe."""

import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path
from random import Random
from statistics import mean
from time import monotonic, perf_counter
from urllib.parse import unquote

import httpx

from axiom.discovery import Candidate, normalize_candidates
from axiom.providers import PublicDiscovery, RepositoryDiscovery, ScholarlyDiscovery, WikipediaDiscovery
from axiom.primary_sources import FederalRegisterDiscovery, PyPIDiscovery
from axiom.ranking import rank
from axiom.semantic import BgeEncoder, SemanticRanker, hybrid_order, reciprocal_rank_fusion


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


def semantic_cases():
    topics = [
        ("How can I stop paying every month?", "Cancel recurring billing", "End your subscription.",
         "Monthly payment schedules", "See when each installment is due."),
        ("Get back into my account after forgetting credentials", "Reset a lost password", "Restore sign-in access.",
         "Account credential storage", "Keep local secrets secure."),
        ("How do I make the service reply faster?", "Reduce API latency", "Tune response time under load.",
         "Service reply format", "Review HTTP response schemas."),
        ("Can I see what changed between two snapshots?", "Compare archived revisions", "Show differences between saved states.",
         "Create new snapshots", "Save a backup of the current state."),
        ("My program runs out of memory", "Diagnose excessive heap usage", "Reduce RAM consumption.",
         "Program startup", "Run the application for the first time."),
        ("Tell me how to hand over ownership", "Transfer administrative control", "Assign a new owner.",
         "Ownership records", "Read the current owner name."),
        ("Print copies on both sides of the sheet", "Enable duplex printing", "Use the front and back of each page.",
         "Print extra copies", "Choose the number of copies."),
        ("Exclude unwanted ads from the inbox", "Configure junk mail filters", "Quarantine unsolicited messages.",
         "Inbox layout", "Organize the inbox by date."),
    ]
    cases = []
    for idx, (query, title, snippet, alternate, gloss) in enumerate(topics):
        target = Candidate(f"https://manual.example/{idx}/answer", title, snippet)
        distractor = Candidate(f"https://manual.example/{idx}/alternate", alternate, gloss)
        others = [Candidate(f"https://manual.example/other/{i}", value[1], value[2])
                  for i, value in enumerate(topics) if i != idx]
        cases.append((query, target.url, [distractor, *others, target]))
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-user-agent", help="Run live Wikipedia probes with a descriptive user agent")
    parser.add_argument("--model-dir", type=Path, help="Measure a locally installed BGE model")
    parser.add_argument("--reference", type=Path, help="Fail on quality regressions against a matching JSON report")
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
            public = PublicDiscovery(provider, ScholarlyDiscovery(client, args.live_user_agent),
                                     RepositoryDiscovery(client, args.live_user_agent),
                                     regulatory=FederalRegisterDiscovery(client, args.live_user_agent),
                                     packages=PyPIDiscovery(client, args.live_user_agent))
            def specialists(query, _):
                docs = normalize_candidates(public(query, search_url=None, account=None,
                                                   deadline=monotonic() + 8))
                return [item for item, _ in rank(query, docs, max_age_days=None)]
            report["primary_source_probe"] = measure(specialists, [
                ("SQLite GitHub repository", "https://github.com/sqlite/sqlite", None),
                ("The FAIR Guiding Principles for scientific data management and stewardship paper",
                 "https://doi.org/10.1038/sdata.2016.18", None),
            ])
            varied = [
                ("Starlette GitHub repository", "https://github.com/Kludex/starlette", None),
                ("Deep residual learning for image recognition paper", "https://doi.org/10.1109/cvpr.2016.90", None),
                ("uvicorn 0.34.0 on PyPI", "https://pypi.org/project/uvicorn/0.34.0/", None),
                ("charset-normalizer 3.3.2 on PyPI", "https://pypi.org/project/charset-normalizer/3.3.2/", None),
                ("Federal Register Standards for Accessible Medical Diagnostic Equipment 2024-16266",
                 "https://www.federalregister.gov/documents/2024/07/25/2024-16266/standards-for-accessible-medical-diagnostic-equipment", None),
            ]
            report["varied_primary_wikipedia_only"] = measure(search, varied)
            report["varied_primary_specialists"] = measure(specialists, varied)
    if args.model_dir:
        before = perf_counter()
        encoder = BgeEncoder(args.model_dir)
        report["model_startup_ms"] = round((perf_counter() - before) * 1000, 3)
        cases = semantic_cases()
        for mode in ("lexical", "semantic", "equal_rrf", "adaptive_hybrid"):
            vector = SemanticRanker(encoder)
            def retrieve(query, docs):
                lexical = [doc.url for doc, _ in rank(query, docs, max_age_days=None)]
                semantic = vector.search(query, docs, deadline=monotonic() + 5) if mode != "lexical" else []
                by_url = {doc.url: doc for doc in docs}
                if mode == "adaptive_hybrid":
                    ordered = hybrid_order(query, lexical, semantic, by_url)
                elif mode == "equal_rrf":
                    ordered = reciprocal_rank_fusion([lexical, semantic[:5]])
                else:
                    ordered = semantic if mode == "semantic" else lexical
                return [by_url[url] for url in ordered]
            report[f"conceptual_{mode}"] = measure(retrieve, cases)
    print(json.dumps(report, indent=2))
    if args.reference:
        previous = json.loads(args.reference.read_text(encoding="utf-8-sig"))
        # Live queries depend on third-party services and stay outside the
        # reproducible local regression gate.
        keys = {"bm25", "bm25_adjusted", "conceptual_lexical",
                "conceptual_semantic", "conceptual_equal_rrf", "conceptual_adaptive_hybrid"}
        for key in sorted(keys & previous.keys()):
            if key not in report or report[key]["queries"] != previous[key]["queries"]:
                parser.exit(1, f"Missing or mismatched evaluation suite: {key}\n")
            for metric in ("recall_at_1", "recall_at_5", "mrr"):
                if report[key][metric] + 1e-9 < previous[key][metric]:
                    parser.exit(1, f"Regression in {key} {metric}\n")


if __name__ == "__main__":
    main()
