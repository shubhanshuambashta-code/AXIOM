"""Deterministic BM25 and lightweight exact and temporal adjustments."""

from datetime import date
from math import log10
import re
from urllib.parse import unquote, urlsplit

from rank_bm25 import BM25Plus

from axiom.discovery import Candidate


TOKEN = re.compile(r"[\w]+(?:[./:+#-]+[\w]+)*(?:\(\)|\+\+|#)?", re.UNICODE)
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)*)(?![\w.]|%)", re.I)
VERSION_CONTEXT = re.compile(r"\b(?:versions?|releases?|stable|docs|compatib\w+|upgrade|v\d)", re.I)
IDENTIFIER = re.compile(r"[_/]|\(\)|[a-z]\d|[a-z]-\d|\+\+|#|[a-z]\.[a-z]", re.I)
CUTOFF = re.compile(
    r"\b(as of|before|by)\s+(\d{4}-\d{2}-\d{2}|[A-Za-z]+\s+\d{1,2},?\s+\d{4})\b", re.I
)
LATEST = re.compile(r"\b(latest|newest|current|most recent)\b", re.I)
PRERELEASE = re.compile(r"\b(alpha|beta|preview|release candidate|pre-release|prerelease|rc\d+)\b", re.I)
STABLE = re.compile(r"\b(stable|final release)\b", re.I)
SCHOLARLY = re.compile(r"\b(paper|proceedings|journal|study|doi)\b|10\.\d{4,}/", re.I)
REPOSITORY = re.compile(r"\b(github|repository|package|library|docs|documentation|releases?)\b", re.I)
STOP = frozenset("a an and are as at be by for from how in is it of on or that the to was were what when where which who with".split())


def tokenize(text: str) -> list[str]:
    return [token for token in TOKEN.findall(text.casefold()) if token not in STOP]


def versions_in(text: str) -> set[str]:
    return set(VERSION.findall(text))


def cutoff_date(query: str) -> tuple[str, date] | None:
    from datetime import datetime

    match = CUTOFF.search(query)
    if match:
        for pattern in ("%Y-%m-%d", "%B %d %Y", "%b %d %Y"):
            try:
                return match[1].lower(), datetime.strptime(match[2].replace(",", ""), pattern).date()
            except ValueError:
                continue
    return None


def candidate_versions(candidate: Candidate) -> set[str]:
    path = unquote(urlsplit(candidate.url).path)
    url_versions = set(re.findall(r"/(?:v|versions?/|releases?/)(\d+\.\d+(?:\.\d+)*)(?=/|$)", path, re.I))
    title_context = " ".join((candidate.title, *candidate.headings))
    return versions_in(" ".join(candidate.versions)) | url_versions | versions_in(title_context)


def rank(query: str, candidates: list[Candidate], *, max_age_days: int | None,
         today: date | None = None, adjustments: bool = True) -> list[tuple[Candidate, str]]:
    tokens = list(dict.fromkeys(tokenize(query)))
    if not tokens or not candidates:
        return []
    today = today or date.today()
    title_tokens = [set(tokenize(item.title)) for item in candidates]
    documents = [tokenize(" ".join((item.title, *item.headings, item.snippet))) for item in candidates]
    if not any(documents):
        return []
    scores = BM25Plus(documents, delta=0).get_scores(tokens)
    exact = {token for token in tokens if IDENTIFIER.search(token)}
    versions = versions_in(query) if VERSION_CONTEXT.search(query) else set()
    historical = cutoff_date(query)
    stable = bool(STABLE.search(query))
    bibliographic_title = tokenize(re.sub(r"\s+(paper|article|study)$", "", query, flags=re.I))
    ranked = []
    for index, (candidate, lexical_score) in enumerate(zip(candidates, scores)):
        document = set(documents[index])
        compatible = versions & candidate_versions(candidate) if versions else set()
        if lexical_score <= 0 and not (adjustments and compatible):
            continue
        score = float(lexical_score)
        explanation = "Matches search terms in available source metadata."
        if adjustments:
            score += 0.9 * len(title_tokens[index].intersection(tokens))
            if title_tokens[index] == set(tokens):
                score += 4.0
            if exact & document:
                score += 3.0 * len(exact & document)
                explanation = "Matches technical identifiers in the query."
            if compatible:
                score += 7.0 * len(compatible)
                explanation = "Matches a requested version in source metadata."
            elif versions and candidate_versions(candidate):
                score -= 3.0
            if stable and PRERELEASE.search(" ".join((candidate.title, *candidate.headings))):
                score -= 3.0
            if candidate.source_kind == "scholarly" and SCHOLARLY.search(query):
                score += 3.0
                if len(bibliographic_title) >= 3 and tokenize(candidate.title) == bibliographic_title:
                    score += 8.0
                    explanation = "The original publication title matches the bibliographic query."
            if candidate.source_kind == "manufacturer" and exact & document:
                score += 4.0
                explanation = "Exact model match in the manufacturer's public sitemap."
            if candidate.source_kind in {"federal_register", "pypi", "official_docs"}:
                score += 3.0
            if candidate.source_kind == "repository" and REPOSITORY.search(query):
                score += 2.0
                if type(candidate.popularity) is int and candidate.popularity > 0:
                    score += min(4.0, log10(candidate.popularity + 1))
            if candidate.published_at:
                if historical and (candidate.published_at > historical[1] or
                                   (candidate.published_at == historical[1] and historical[0] == "before")):
                    score -= 2.5
                elif max_age_days and (today - candidate.published_at).days > max_age_days:
                    score -= 2.5
                elif max_age_days or (LATEST.search(query) and not versions and not historical):
                    age = max(0, (today - candidate.published_at).days)
                    score += 1.5 / (1 + age / 365)
        ranked.append((-score, index, candidate, explanation))
    ranked.sort(key=lambda result: (result[0], result[1]))
    if adjustments and len(versions) > 1:
        represented = set()
        first, rest = [], []
        for entry in ranked:
            matches = candidate_versions(entry[2]) & versions
            if matches - represented:
                first.append(entry)
                represented |= matches
            else:
                rest.append(entry)
        ranked = first + rest
    return [(candidate, explanation) for _, _, candidate, explanation in ranked]
