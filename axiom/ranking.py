"""Deterministic BM25 and lightweight exact and temporal adjustments."""

from datetime import date
import re
from urllib.parse import unquote, urlsplit

from rank_bm25 import BM25Plus

from axiom.discovery import Candidate


TOKEN = re.compile(r"[\w]+(?:[./:+#-]+[\w]+)*(?:\(\)|\+\+|#)?", re.UNICODE)
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)*)(?![\w.]|%)", re.I)
VERSION_CONTEXT = re.compile(r"\b(?:versions?|releases?|stable|docs|compatib\w+|upgrade|v\d)", re.I)
IDENTIFIER = re.compile(r"[_/]|\(\)|[a-z]\d|[a-z]-\d|\+\+|#|[a-z]\.[a-z]", re.I)
CUTOFF = re.compile(r"\b(as of|before|by)\s+(\d{4}-\d{2}-\d{2})\b", re.I)
LATEST = re.compile(r"\b(latest|newest|current|most recent)\b", re.I)
STOP = frozenset("a an and are as at be by for from how in is it of on or that the to was were what when where which who with".split())


def tokenize(text: str) -> list[str]:
    return [token for token in TOKEN.findall(text.casefold()) if token not in STOP]


def versions_in(text: str) -> set[str]:
    return set(VERSION.findall(text))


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
    cutoff_match = CUTOFF.search(query)
    try:
        cutoff = date.fromisoformat(cutoff_match[2]) if cutoff_match else None
    except ValueError:
        cutoff = None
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
            if candidate.published_at:
                if cutoff and (candidate.published_at > cutoff or
                               (candidate.published_at == cutoff and cutoff_match[1].lower() == "before")):
                    score -= 2.5
                elif max_age_days and (today - candidate.published_at).days > max_age_days:
                    score -= 2.5
                elif max_age_days or (LATEST.search(query) and not versions and not cutoff):
                    age = max(0, (today - candidate.published_at).days)
                    score += 1.5 / (1 + age / 365)
        ranked.append((-score, index, candidate, explanation))
    ranked.sort(key=lambda result: (result[0], result[1]))
    return [(candidate, explanation) for _, _, candidate, explanation in ranked]
