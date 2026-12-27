"""Select small, citable quotes from evidence that has already been screened."""

import re

from axiom.extraction.evidence_extractor import evidence_topics
from axiom.ranking import VERSION_CONTEXT, tokenize, versions_in

_BOUNDARY = re.compile(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9])")
_MAX_QUOTE_CHARS = 420


def select_quotes(query: str, passages: list[dict]) -> list[dict]:
    asked = set(tokenize(query))
    requested_versions = versions_in(query) if VERSION_CONTEXT.search(query) else set()
    ranked = []
    seen = set()
    for passage in passages:
        for raw in _BOUNDARY.split(passage.get("content", "")):
            quote = raw.strip()
            fingerprint = " ".join(quote.casefold().split())
            if not 8 <= len(quote) <= _MAX_QUOTE_CHARS or fingerprint in seen:
                continue
            words = set(tokenize(quote))
            overlap = asked & words
            topics = evidence_topics(query, quote)
            if requested_versions and requested_versions & versions_in(quote):
                topics.add("version")
            if not overlap and not topics:
                continue
            seen.add(fingerprint)
            score = len(overlap) * 2 + len(topics) * 8 + ("processor" in topics) * 2
            ranked.append((score, topics, {
                "section": passage["section"], "slice_id": passage["slice_id"], "quote": quote,
            }))
    ranked.sort(key=lambda item: -item[0])
    if not ranked:
        return []
    _, first_topics, first = ranked[0]
    selected = [first]
    for _, topics, candidate in ranked[1:]:
        if topics - first_topics or not first_topics and candidate["section"] != first["section"]:
            selected.append(candidate)
            break
    return selected
