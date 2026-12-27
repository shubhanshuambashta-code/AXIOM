"""Hierarchical document tree with deterministic snapshot-scoped slice IDs."""

from dataclasses import dataclass
import hashlib
import re
from typing import Any

from axiom.extraction.document_parser import DocumentBlock, ParsedDocument
from axiom.intelligence.token_budget import estimate_tokens
from axiom.ranking import VERSION_CONTEXT, tokenize, versions_in

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(text: str, max_len: int = 28) -> str:
    s = _SLUG_RE.sub("-", text.casefold()).strip("-")
    return (s[:max_len].strip("-") or "section")


def _make_slice_id(snapshot_id: str, path: tuple[str, ...], occurrence: int, content_preview: str) -> str:
    leaf = _slug(path[-1] if path else "overview")
    digest_input = f"{snapshot_id}\x00{' > '.join(path)}\x00{occurrence}\x00{content_preview[:200]}"
    short_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:8]
    return f"s-{leaf}-{occurrence}-{short_hash}"


@dataclass(frozen=True)
class DocumentSlice:
    slice_id: str
    kind: str  # "lead" | "section" | "table" | "code" | "list"
    title: str
    level: int
    path: tuple[str, ...]
    text: str
    tokens: int
    has_table: bool
    has_code: bool
    tables: tuple[dict[str, Any], ...] = ()
    code_blocks: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "slice_id": self.slice_id,
            "kind": self.kind,
            "title": self.title,
            "level": self.level,
            "path": list(self.path),
            "text": self.text,
            "tokens": self.tokens,
            "has_table": self.has_table,
            "has_code": self.has_code,
            "tables": list(self.tables),
            "code_blocks": list(self.code_blocks),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentSlice":
        return cls(
            slice_id=data["slice_id"],
            kind=data["kind"],
            title=data["title"],
            level=int(data.get("level", 1)),
            path=tuple(data.get("path", ())),
            text=data.get("text", ""),
            tokens=int(data.get("tokens", estimate_tokens(data.get("text", "")))),
            has_table=bool(data.get("has_table", False)),
            has_code=bool(data.get("has_code", False)),
            tables=tuple(data.get("tables", ())),
            code_blocks=tuple(data.get("code_blocks", ())),
        )


def build_slices(doc: ParsedDocument, *, snapshot_id: str) -> list[DocumentSlice]:
    """Convert flat parsed blocks into a hierarchical, uniquely-addressed slice list."""
    sections: list[tuple[tuple[str, ...], int, list[DocumentBlock]]] = []
    heading_stack: list[tuple[int, str]] = []
    current_path: tuple[str, ...] = (doc.title or "Overview",)
    current_level = 1
    current_blocks: list[DocumentBlock] = []

    def flush() -> None:
        if current_blocks:
            sections.append((current_path, current_level, list(current_blocks)))
            current_blocks.clear()

    for block in doc.blocks:
        if block.kind == "heading":
            flush()
            while heading_stack and heading_stack[-1][0] >= block.level:
                heading_stack.pop()
            heading_stack.append((block.level, block.text))
            current_path = tuple(title for _, title in heading_stack)
            current_level = block.level
        else:
            current_blocks.append(block)
    flush()

    slices: list[DocumentSlice] = []
    path_counts: dict[tuple[str, ...], int] = {}

    for path, level, blocks in sections:
        occurrence = path_counts.get(path, 0) + 1
        path_counts[path] = occurrence
        title = path[-1] if path else doc.title or "Overview"
        combined_text = "\n\n".join(b.text for b in blocks if b.text.strip()).strip()
        if not combined_text:
            continue
        tables = tuple(
            {"headers": list(b.headers), "rows": [list(r) for r in b.rows], "markdown": b.text}
            for b in blocks
            if b.kind == "table"
        )
        code_blocks = tuple(b.text for b in blocks if b.kind == "code")
        has_table = bool(tables)
        has_code = bool(code_blocks)
        if not heading_stack and occurrence == 1 and level == 1 and len(sections) > 1:
            kind = "lead"
        elif has_table and len(blocks) == len(tables):
            kind = "table"
        elif has_code and len(blocks) == len(code_blocks):
            kind = "code"
        elif all(b.kind == "list" for b in blocks):
            kind = "list"
        else:
            kind = "section"
        slice_id = _make_slice_id(snapshot_id, path, occurrence, combined_text)
        display_title = title if occurrence == 1 else f"{title} ({occurrence})"
        slices.append(
            DocumentSlice(
                slice_id=slice_id,
                kind=kind,
                title=display_title[:200],
                level=level,
                path=path,
                text=combined_text,
                tokens=estimate_tokens(combined_text),
                has_table=has_table,
                has_code=has_code,
                tables=tables,
                code_blocks=code_blocks,
            )
        )

    if not slices:
        fallback_text = doc.title or "No readable content extracted."
        slice_id = _make_slice_id(snapshot_id, (doc.title or "overview",), 1, fallback_text)
        slices.append(
            DocumentSlice(
                slice_id=slice_id,
                kind="section",
                title=(doc.title or "Overview")[:200],
                level=1,
                path=(doc.title or "Overview",),
                text=fallback_text,
                tokens=estimate_tokens(fallback_text),
                has_table=False,
                has_code=False,
            )
        )
    return slices


def serialize_document(doc: ParsedDocument, slices: list[DocumentSlice]) -> dict[str, Any]:
    return {
        "url": doc.url,
        "title": doc.title,
        "published_date": doc.published_date,
        "versions": list(doc.versions),
        "hidden_segments": list(doc.hidden_segments),
        "links": [{"url": lk.url, "text": lk.text, "context": lk.context} for lk in doc.links],
        "slices": [s.to_dict() for s in slices],
    }


def build_outline(
    slices: list[DocumentSlice],
    *,
    query: str | None = None,
    max_slices: int = 200,
    max_bytes: int = 65536,
) -> list[dict[str, Any]]:
    """Build a compact /inspect outline, gently prioritizing query-relevant slices."""
    ordered = list(slices)
    if query and query.strip():
        q_terms = set(tokenize(query))
        requested_versions = versions_in(query) if VERSION_CONTEXT.search(query) else set()
        if q_terms:
            def score_slice(pair: tuple[int, DocumentSlice]) -> tuple[float, int]:
                idx, sl = pair
                title_hits = len(q_terms & set(tokenize(" ".join(sl.path))))
                body_hits = len(q_terms & set(tokenize(sl.text[:3000])))
                score = title_hits * 3.0 + body_hits
                if requested_versions:
                    score += 8 * len(requested_versions & versions_in(sl.title))
                    score += 5 * len(requested_versions & versions_in(sl.text[:3000]))
                return (-score, idx)

            ordered = [sl for _, sl in sorted(enumerate(slices), key=score_slice)]

    outline: list[dict[str, Any]] = []
    # Rough running byte check; caller also verifies exact JSON payload size.
    running_bytes = 64
    for sl in ordered[:max_slices]:
        entry = {
            "slice_id": sl.slice_id,
            "kind": sl.kind,
            "title": sl.title,
            "tokens": sl.tokens,
        }
        est_size = len(entry["slice_id"]) + len(entry["kind"]) + len(entry["title"]) + 48
        if outline and running_bytes + est_size > max_bytes - 512:
            break
        outline.append(entry)
        running_bytes += est_size
    return outline
