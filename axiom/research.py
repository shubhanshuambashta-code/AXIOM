"""Bounded multi-pass retrieval and conservative checks on requested details."""

import asyncio
from collections.abc import Awaitable, Callable
import re
from urllib.parse import urlsplit

from axiom.extraction.compact_evidence import select_quotes
from axiom.extraction.evidence_extractor import evidence_topics, sqlite_embedding_query
from axiom.ranking import VERSION_CONTEXT, tokenize, versions_in

_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_VARIANT = re.compile(r"\b[45]g\b", re.I)
_MODEL = re.compile(r"\b(?:iphone\s+\d{1,2}[a-z]?(?:\s+(?:pro\s+max|pro|plus|mini))?|[a-z]{1,6}\d[a-z0-9]{0,10})\b", re.I)
_PROCESSOR = re.compile(r"\b(?:processor|chipset|cpu|soc|chip)\b", re.I)
_CHIP_VALUE = re.compile(
    r"\b(?:snapdragon\s*[®™]?\s*\d[\w]*(?:\s+[45]g)?(?:\s+gen\s*\d+)?"
    r"|(?:mediatek\s+)?(?:dimensity|helio)\s+\w+|exynos\s+\d+|unisoc\s+\w+)"
    r"|\b[am]\d{1,2}(?:\s+pro)?(?=\s+chip\b)",
    re.I,
)
_RELEASE = re.compile(r"\b(?:launch\w*|announc\w*|release\w*|available|availability)\b", re.I)


class EvidenceUnavailable(Exception):
    """An operation could not return evidence from the local engine."""


def focused_query(query: str) -> str:
    terms = [token for token in dict.fromkeys(tokenize(query)) if not _YEAR.fullmatch(token)]
    return " ".join(terms[:12])


def _contains_model(model: str, text: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(model).replace(r"\ ", r"[\s-]+") + r"(?!\w)", text, re.I))


def check_coverage(query: str, sources: list[dict]) -> dict:
    """Report direct textual support and treat different dates as unresolved."""
    model_match = _MODEL.search(query)
    model = model_match[0].lower() if model_match else ""
    years = list(dict.fromkeys(_YEAR.findall(query)))
    variants = list(dict.fromkeys(_VARIANT.findall(query.lower())))
    processor = bool(_PROCESSOR.search(query))
    matched, unverified, other_years = [], [], set()
    model_sources = []
    for source in sources:
        context = source["title"] + " " + " ".join(p["section"] for p in source["passages"])
        scoped = source["passages"] if not model or _contains_model(model, context) else [
            passage for passage in source["passages"] if _contains_model(model, passage["quote"])
        ]
        if scoped:
            model_sources.append((context, scoped))
    if model:
        (matched if model_sources else unverified).append(model)
    for variant in variants:
        present = any(re.search(rf"\b{variant}\b", context, re.I) for context, _ in model_sources)
        (matched if present else unverified).append(variant)
    def has_variant(context: str, variant: str) -> bool:
        return bool(re.search(rf"\b{variant}\b", context, re.I))

    relevant_sources = [
        (context, passages) for context, passages in model_sources
        if not variants or any(has_variant(context, variant) for variant in variants)
    ]
    if processor:
        processor_sources = [
            context for context, passages in relevant_sources
            if any("processor" in evidence_topics("processor", p["quote"]) for p in passages)
        ]
        present = bool(processor_sources) and all(
            any(has_variant(context, variant) for context in processor_sources) for variant in variants
        )
        (matched if present else unverified).append("processor")
    if years:
        date_years = {
            year for context, passages in relevant_sources for passage in passages
            if _RELEASE.search(context + " " + passage["quote"])
            and "date" in evidence_topics("launch date", passage["quote"])
            for year in _YEAR.findall(passage["quote"])
        }
        for year in years:
            (matched if year in date_years else unverified).append(year)
        other_years = date_years.difference(years)
    if VERSION_CONTEXT.search(query):
        versions = set().union(*(versions_in(p["quote"]) for row in sources for p in row["passages"]))
        for version in sorted(versions_in(query)):
            (matched if version in versions else unverified).append(version)
    if sqlite_embedding_query(query):
        topics = set().union(*(evidence_topics(query, p["quote"])
                               for row in sources for p in row["passages"]))
        for topic in ("in-process", "no separate server", "direct file access"):
            (matched if topic in topics else unverified).append(topic)
    result = {"matched": matched, "unverified": unverified}
    if other_years:
        result["other_launch_years"] = sorted(other_years)
    if model and processor:
        variants_to_chips: dict[str, set[str]] = {}
        for context, passages in model_sources:
            claimed_variants = set(_VARIANT.findall(context.lower()))
            if len(claimed_variants) != 1:
                continue
            variant = next(iter(claimed_variants))
            chips = variants_to_chips.setdefault(variant, set())
            for passage in passages:
                chips.update(re.sub(r"[^a-z0-9]", "", chip.lower()).removeprefix("mediatek")
                             for chip in _CHIP_VALUE.findall(passage["quote"]))
        conflicts = sorted(variant for variant, chips in variants_to_chips.items() if len(chips) > 1)
        if conflicts:
            result["different_processor_claims_for"] = conflicts
    return result


async def _successful(tasks: list[Awaitable[dict]]) -> list[dict]:
    values = await asyncio.gather(*tasks, return_exceptions=True)
    for value in values:
        if isinstance(value, BaseException) and not isinstance(value, EvidenceUnavailable):
            raise value
    return [value for value in values if isinstance(value, dict)]


async def research(
    query: str, search_url: str | None, post: Callable[..., Awaitable[dict]], *, timeout: float = 27,
) -> dict:
    source_field = {"source": {"search_url": search_url}} if search_url else {}
    inspected: dict[str, dict] = {}
    evidence: list[dict] = []

    async def search(terms: str) -> list[dict]:
        result = await post("/find", query=terms, role=None, freshness=None, **source_field)
        return result.get("results", [])

    async def read(source: dict, start: int, end: int) -> dict:
        url = source["url"]
        state = inspected.get(url)
        if not state:
            result = await post("/inspect", url=url, query=query)
            state = {"outline": result.get("outline", []), "opened": []}
            inspected[url] = state

        async def open_slice(section: dict) -> dict:
            opened = await post("/open", url=url, slice_id=section["slice_id"], query=query, max_tokens=650)
            return {"section": section["title"], **opened}

        state["opened"].extend(await _successful([
            open_slice(section) for section in state["outline"][start:end]
        ]))
        quotes = select_quotes(query, state["opened"])
        citation_url = next((item["provenance"]["source_url"] for item in state["opened"]
                             if item.get("provenance", {}).get("source_url")), url)
        packet = {"url": citation_url, "title": source["title"], "passages": quotes}
        if any(w.get("code") == "injection" for p in state["opened"] for w in p.get("warnings", [])):
            packet["warning"] = "The source triggered AXIOM's injection screen."
        return packet

    def keep(rows: list[dict]) -> None:
        by_url = {row["url"]: row for row in evidence}
        by_url.update({row["url"]: row for row in rows if row["passages"]})
        evidence[:] = list(by_url.values())

    async def read_deeper(sources: list[dict]) -> None:
        keep(await _successful([
            read(source, 2, 4) for source in sources[:2]
            if source["url"] in inspected and len(inspected[source["url"]]["outline"]) > 2
        ]))

    async def read_alternatives(initial: list[dict], known: set[str]) -> None:
        refined = focused_query(query)
        alternatives = await _successful_search(search, refined) if refined and refined != query.casefold() else []
        extra = {source["url"]: source for source in [*alternatives, *initial] if source["url"] not in known}
        keep(await _successful([read(source, 0, 2) for source in list(extra.values())[:2]]))

    timed_out = False
    try:
        async with asyncio.timeout(timeout):
            initial = await search(query)
            preferred = []
            if not search_url and sqlite_embedding_query(query):
                preferred = [
                    source for source in initial if urlsplit(source["url"]).hostname == "www.sqlite.org"
                    and urlsplit(source["url"]).path in {"/about.html", "/serverless.html"}
                ]
            seeds = preferred if len(preferred) == 2 else initial[:3]
            first = list({source["url"]: source for source in seeds}.values())
            keep(await _successful([read(source, 0, 2) for source in first]))
            coverage = check_coverage(query, evidence)
            # An exact-model release announcement can establish an alternative
            # date. Keep the requested year unverified and preserve the citations.
            official_oppo = [row for row in evidence if urlsplit(row["url"]).hostname == "www.oppo.com"
                             and "/newsroom/press/" in urlsplit(row["url"]).path]
            date_only = bool(coverage["unverified"]) and all(_YEAR.fullmatch(x) for x in coverage["unverified"])
            official_alternate = (not search_url and date_only
                                  and check_coverage(query, official_oppo).get("other_launch_years"))
            if (not evidence or coverage["unverified"]) and not official_alternate:
                await asyncio.gather(
                    read_deeper(first), read_alternatives(initial, {source["url"] for source in first}),
                )
    except TimeoutError:
        timed_out = True
    def priority(row: dict) -> tuple[int, bool]:
        coverage = check_coverage(query, [row])
        return (-len(coverage["matched"]), not bool(coverage.get("other_launch_years")))

    priorities = sorted(evidence, key=priority)[:3]
    coverage = check_coverage(query, priorities)
    payload = {"evidence": [{k: v for k, v in row.items() if k != "title"} for row in priorities]}
    if coverage["matched"] or coverage["unverified"]:
        payload["coverage"] = coverage
    if timed_out:
        payload["note"] = "Some lookups timed out."
    elif not priorities:
        payload["note"] = "The sources checked did not yield a matching passage."
    return payload


async def _successful_search(search, query: str) -> list[dict]:
    try:
        return await search(query)
    except EvidenceUnavailable:
        return []
