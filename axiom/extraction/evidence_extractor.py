"""Evidence Scalpel: extracts the smallest sufficient evidence unit with qualifiers."""

import re
from typing import Any

from axiom.extraction.section_tree import DocumentSlice
from axiom.intelligence.token_budget import apply_token_budget, estimate_tokens
from axiom.ranking import tokenize

_QUALIFIER_RE = re.compile(
    r"\b(?:only|except|unless|however|deprecated|removed|added|changed|note|warning|"
    r"as of|starting|until|before|after|minimum|maximum|default|requires|limit)\b",
    re.I,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9`\"'])|\n+")
_SQLITE_EMBEDDING = re.compile(
    r"\b(?:embedded|in.process|serverless|inside|architecture|server process|how.+work[s]?)\b", re.I,
)
_EMBEDDING_CLUES = {
    "in-process": re.compile(r"\bin.process library\b|\b(?:within|in) the same process\b", re.I),
    "no separate server": re.compile(
        r"\b(?:no|without (?:a |an )?|does not have (?:a )?|does not require (?:a )?)"
        r"\s*(?:(?:separate|intermediary|database)\s+)?server(?:\s+process)?\b",
        re.I,
    ),
    "direct file access": re.compile(
        r"\b(?:reads? and writes?|access(?:es)?)\s+directly\b.*\b(?:files?|disk)\b",
        re.I,
    ),
}


def sqlite_embedding_query(query: str) -> bool:
    return bool(re.search(r"\bsqlite\b", query, re.I) and _SQLITE_EMBEDDING.search(query))


_PROCESSOR_QUERY = re.compile(r"\b(?:processor|chipset|cpu|soc|system.on.chip)\b", re.I)
_PROCESSOR_TERMS = frozenset({"processor", "chipset", "cpu", "soc", "snapdragon", "dimensity",
                              "mediatek", "helio", "exynos", "unisoc", "bionic"})
_PROCESSOR_VALUE = re.compile(
    r"\b(?:snapdragon|dimensity|helio|exynos|unisoc|bionic|mediatek|qualcomm)\b|\b[am]\d{1,2}(?:\s+pro)?\s+chip\b", re.I,
)
_DATED_QUERY = re.compile(r"\b(?:19|20)\d{2}\b|\b(?:launch(?:ed)?|released|release date)\b", re.I)
_DATE_VALUE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+(?:\d{1,2}(?:st|nd|rd|th)?[ ,]+)?(?:19|20)\d{2}\b",
    re.I,
)
_CODE_ASK_RE = re.compile(r"\b(?:code|example|snippet|syntax|api|signature|command|usage|install|import)\b", re.I)


def evidence_topics(query: str, text: str) -> set[str]:
    """Recognize the same hardware and date clues used in query-focused extraction."""
    topics = {name for name, pattern in _EMBEDDING_CLUES.items() if pattern.search(text)} if sqlite_embedding_query(query) else set()
    if _PROCESSOR_QUERY.search(query) and _PROCESSOR_VALUE.search(text):
        topics.add("processor")
    if _DATED_QUERY.search(query) and _DATE_VALUE.search(text):
        topics.add("date")
    return topics


def _format_table_rows(headers: list[str], rows: list[list[str]]) -> str:
    if not headers and not rows:
        return ""
    col_count = max([len(headers), *(len(r) for r in rows)]) if (headers or rows) else 0
    lines: list[str] = []
    if headers:
        padded = headers + [""] * (col_count - len(headers))
        lines.append("| " + " | ".join(padded) + " |")
        lines.append("| " + " | ".join("---" for _ in padded) + " |")
    for row in rows:
        padded = row + [""] * (col_count - len(row))
        lines.append("| " + " | ".join(padded) + " |")
    return "\n".join(lines)


def _extract_matching_tables(
    tables: tuple[dict[str, Any], ...],
    q_terms: set[str],
    *,
    max_rows_per_table: int = 8,
) -> list[str]:
    extracted: list[str] = []
    for tbl in tables:
        headers = list(tbl.get("headers") or [])
        rows = [list(r) for r in (tbl.get("rows") or [])]
        if not rows:
            continue
        header_tokens = set(tokenize(" ".join(headers)))
        scored_rows: list[tuple[float, int, list[str]]] = []
        for idx, row in enumerate(rows):
            r_text = " ".join(row)
            r_tokens = set(tokenize(r_text))
            overlap = len(q_terms & r_tokens)
            if overlap <= 0:
                continue
            bonus = 0.5 if any(ch.isdigit() for ch in r_text) else 0.0
            scored_rows.append((overlap * 2.0 + bonus, idx, row))
        if scored_rows:
            chosen = sorted(scored_rows, key=lambda x: (-x[0], x[1]))[:max_rows_per_table]
            chosen_rows = [row for _, _, row in sorted(chosen, key=lambda x: x[1])]
            extracted.append(_format_table_rows(headers, chosen_rows))
        elif q_terms & header_tokens and len(rows) <= max_rows_per_table:
            extracted.append(_format_table_rows(headers, rows))
    return extracted


def extract_evidence(
    doc_slice: DocumentSlice,
    *,
    query: str | None = None,
    max_tokens: int = 2000,
    use_scalpel: bool = True,
    use_token_budget: bool = True,
) -> tuple[str, str, bool]:
    """Extract precise evidence from a slice.

    Returns `(content, extraction_type, was_truncated)`.
    """
    full_text = doc_slice.text.strip()
    if not full_text:
        return "", "full_section", False

    # If Scalpel is disabled, or no query given, or section already fits comfortably:
    if not use_scalpel or not query or not query.strip():
        if use_token_budget:
            content, truncated = apply_token_budget(full_text, max_tokens, query=query)
            return content, "full_section" if not truncated else "excerpt", truncated
        return full_text, "full_section", False

    if estimate_tokens(full_text) <= min(max_tokens, 320):
        # Already concise — keep entire section so no qualifiers/context are ever lost.
        return full_text, "full_section", False

    q_terms = set(tokenize(query))
    if not q_terms:
        if use_token_budget:
            content, truncated = apply_token_budget(full_text, max_tokens, query=query)
            return content, "excerpt" if truncated else "full_section", truncated
        return full_text, "full_section", False

    processor_query = bool(_PROCESSOR_QUERY.search(query))
    date_query = bool(_DATED_QUERY.search(query))
    embedding_query = sqlite_embedding_query(query)
    if processor_query:
        q_terms.update(_PROCESSOR_TERMS)
    snippets: list[str] = []
    extraction_type = "full_section"

    # 1. Table row scalpel (always preserves column headers!)
    if doc_slice.has_table and doc_slice.tables:
        table_hits = _extract_matching_tables(doc_slice.tables, q_terms)
        if table_hits:
            snippets.extend(table_hits)
            extraction_type = "table_rows"

    # 2. Code block scalpel when query asks for code/API or overlaps code symbols
    if doc_slice.has_code and doc_slice.code_blocks:
        wants_code = bool(_CODE_ASK_RE.search(query))
        for code in doc_slice.code_blocks:
            overlap = len(q_terms & set(tokenize(code)))
            if wants_code or overlap >= 2:
                snippets.append(code)
                if extraction_type == "full_section":
                    extraction_type = "code_block"

    # 3. Targeted sentence selection preserving adjacent qualifiers
    prose_without_code = re.sub(r"```[\s\S]*?```", "", full_text)
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(prose_without_code) if s.strip() and not s.strip().startswith("|")]
    if sentences:
        scored: list[tuple[float, int]] = []
        for idx, sent in enumerate(sentences):
            s_terms = set(tokenize(sent))
            overlap = len(q_terms & s_terms)
            processor_value = processor_query and bool(_PROCESSOR_VALUE.search(sent))
            date_value = date_query and bool(_DATE_VALUE.search(sent))
            architecture_topics = len(evidence_topics(query, sent)) if embedding_query else 0
            if overlap <= 0 and not processor_value and not date_value and not architecture_topics:
                continue
            score = (overlap * 2.0 + processor_value * 10.0 + date_value * 5.0
                     + architecture_topics * 8.0)
            if any(ch.isdigit() for ch in sent):
                score += 0.6
            if _QUALIFIER_RE.search(sent):
                score += 0.4
            scored.append((score, idx))
        if scored:
            keep_indices: set[int] = set()
            for _, idx in sorted(scored, key=lambda x: (-x[0], x[1]))[:6]:
                keep_indices.add(idx)
                # Keep adjacent qualifier sentence so caveats/negations are never lost
                if idx + 1 < len(sentences) and _QUALIFIER_RE.search(sentences[idx + 1]):
                    keep_indices.add(idx + 1)
                if idx - 1 >= 0 and _QUALIFIER_RE.search(sentences[idx - 1]):
                    keep_indices.add(idx - 1)
            if processor_query or date_query or embedding_query:
                # Separate key evidence units so the budget can retain hardware
                # and date lines even in a large product page.
                selected_prose = "\n\n".join(sentences[i] for i in sorted(keep_indices))
            else:
                selected_prose = " ".join(sentences[i] for i in sorted(keep_indices))
            if selected_prose:
                snippets.insert(0, selected_prose)
                if extraction_type == "full_section":
                    extraction_type = "targeted_sentences"

    if not snippets:
        if use_token_budget:
            content, truncated = apply_token_budget(full_text, max_tokens, query=query)
            return content, "excerpt" if truncated else "full_section", truncated
        return full_text, "full_section", False

    combined = "\n\n".join(snippets).strip()
    if use_token_budget:
        combined, truncated = apply_token_budget(combined, max_tokens, query=query)
        return combined, extraction_type, truncated
    return combined, extraction_type, False
