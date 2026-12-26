"""Conservative token estimation, deduplication, and budget enforcement."""

import re

from axiom.ranking import tokenize

_CODE_BLOCK_RE = re.compile(r"(```[\s\S]*?```)")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    # Conservative approximation (~3.5 chars/token for mixed prose/code/numbers).
    return max(1, (len(text) + 3) // 4)


def dedupe_lines(text: str) -> str:
    """Remove repeated boilerplate prose lines while keeping code blocks intact."""
    if not text:
        return ""
    parts = _CODE_BLOCK_RE.split(text)
    seen: set[str] = set()
    output: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            output.append(part)
            continue
        lines_out: list[str] = []
        for line in part.splitlines():
            stripped = line.strip()
            if not stripped:
                if lines_out and lines_out[-1] != "":
                    lines_out.append("")
                continue
            # Keep markdown table separators and short structural lines
            if set(stripped) <= set("|-: ") or len(stripped) < 16:
                lines_out.append(line)
                continue
            norm = " ".join(stripped.casefold().split())
            if norm in seen:
                continue
            seen.add(norm)
            lines_out.append(line)
        output.append("\n".join(lines_out))
    return "\n".join(chunk for chunk in output if chunk != "").strip()


def apply_token_budget(
    text: str,
    max_tokens: int,
    *,
    query: str | None = None,
) -> tuple[str, bool]:
    """Fit text within `max_tokens` without silently dropping high-value facts."""
    cleaned = dedupe_lines(text)
    if max_tokens <= 0 or estimate_tokens(cleaned) <= max_tokens:
        return cleaned, False

    max_chars = max(64, max_tokens * 4)
    if not query:
        trimmed = cleaned[:max_chars]
        # Prefer cutting on a line or sentence boundary
        for sep in ("\n\n", "\n", ". "):
            cut = trimmed.rfind(sep)
            if cut >= max_chars // 2:
                trimmed = trimmed[: cut + (1 if sep == ". " else 0)]
                break
        return trimmed.rstrip(), True

    query_terms = set(tokenize(query))
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    if len(paragraphs) <= 1:
        trimmed = cleaned[:max_chars]
        cut = trimmed.rfind(" ")
        if cut >= max_chars // 2:
            trimmed = trimmed[:cut]
        return trimmed.rstrip(), True

    scored: list[tuple[float, int, str]] = []
    for idx, para in enumerate(paragraphs):
        p_terms = set(tokenize(para))
        overlap = len(query_terms & p_terms)
        has_digits = 0.5 if any(ch.isdigit() for ch in para) else 0.0
        pos_bonus = 0.3 if idx == 0 else 0.0
        scored.append((overlap * 2.0 + has_digits + pos_bonus, idx, para))

    # Pick highest-scoring paragraphs while staying inside char budget, then restore order.
    selected_idx: set[int] = set()
    used_chars = 0
    for score, idx, para in sorted(scored, key=lambda item: (-item[0], item[1])):
        extra = len(para) + (2 if selected_idx else 0)
        if used_chars + extra <= max_chars:
            selected_idx.add(idx)
            used_chars += extra
        elif not selected_idx:
            snippet = para[:max_chars].rstrip()
            return snippet, True

    result = "\n\n".join(paragraphs[i] for i in sorted(selected_idx))
    return result, len(selected_idx) < len(paragraphs)
