"""Structured HTML & text parser with hidden-DOM isolation and link discovery."""

from dataclasses import dataclass
from datetime import date, datetime
import json
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from axiom.discovery import normalize_url
from axiom.ranking import versions_in

_DROP_TAGS = frozenset({"script", "style", "noscript", "iframe", "template"})
_MESSAGE_SELECTOR = (
    '[itemtype$="/Comment"], [itemtype$="/DiscussionForumPosting"], '
    '[role="log"] > [role="listitem"], [role="log"] > article, '
    '[role="log"] > [role="list"] > [role="listitem"]'
)
_BLOCK_TAGS = frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "section",
    "article", "main", "aside", "pre", "table", "ul", "ol",
    "blockquote", "dl", "figure", "figcaption", "axiom-graphic",
})
_CHROME_TAGS = frozenset({"nav", "footer", "header"})
_HIDDEN_STYLE_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|"
    r"font-size\s*:\s*0(?:px|em|rem|%)?\s*(?:;|$)|text-indent\s*:\s*-\d{3,}px|"
    r"left\s*:\s*-\d{3,}px|top\s*:\s*-\d{3,}px|"
    r"color\s*:\s*(?:#fff(?:fff)?|white|rgba?\(\s*255\s*,\s*255\s*,\s*255\b))",
    re.I,
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_NAMED_DATE_RE = re.compile(
    r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4})\b",
    re.I,
)


@dataclass(frozen=True)
class DocumentBlock:
    kind: str  # "heading" | "paragraph" | "list" | "table" | "code"
    text: str
    level: int = 0
    rows: tuple[tuple[str, ...], ...] = ()
    headers: tuple[str, ...] = ()
    language: str = ""


@dataclass(frozen=True)
class ExtractedLink:
    url: str
    text: str
    context: str = ""


@dataclass(frozen=True)
class ParsedDocument:
    url: str
    title: str
    blocks: tuple[DocumentBlock, ...]
    links: tuple[ExtractedLink, ...]
    published_date: str | None = None
    versions: tuple[str, ...] = ()
    hidden_segments: tuple[str, ...] = ()


def _clean_inline(text: str) -> str:
    return " ".join(text.split())


def _is_hidden_tag(tag: Tag) -> bool:
    if not isinstance(tag, Tag):
        return False
    if tag.has_attr("hidden"):
        return True
    aria = str(tag.get("aria-hidden", "")).strip().lower()
    if aria == "true":
        return True
    style = str(tag.get("style", ""))
    if style and _HIDDEN_STYLE_RE.search(style):
        return True
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    lowered_classes = {c.lower() for c in classes}
    if lowered_classes & {"sr-only", "visually-hidden", "hidden", "d-none"}:
        return True
    return False


def _parse_date_candidate(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    raw = raw.strip()
    iso = _ISO_DATE_RE.search(raw)
    if iso:
        try:
            return date.fromisoformat(iso.group(1)).isoformat()
        except ValueError:
            pass
    named = _NAMED_DATE_RE.search(raw)
    if named:
        cleaned = named.group(1).replace(",", "")
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.strptime(cleaned, fmt).date().isoformat()
            except ValueError:
                continue
    return None


def _extract_published_date(soup: BeautifulSoup) -> str | None:
    meta_keys = (
        ("property", "article:published_time"),
        ("property", "og:published_time"),
        ("name", "pubdate"),
        ("name", "publishdate"),
        ("name", "publish-date"),
        ("name", "date"),
        ("name", "dcterms.created"),
        ("name", "dc.date"),
        ("name", "dc.date.issued"),
        ("itemprop", "datePublished"),
    )
    for attr, value in meta_keys:
        tag = soup.find("meta", attrs={attr: re.compile(rf"^{re.escape(value)}$", re.I)})
        if tag and tag.get("content"):
            parsed = _parse_date_candidate(str(tag["content"]))
            if parsed:
                return parsed
    # JSON-LD datePublished
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        try:
            payload = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if isinstance(item, dict):
                parsed = _parse_date_candidate(item.get("datePublished"))
                if parsed:
                    return parsed
    # Explicit <time datetime="..."> near article/main
    container = soup.find("article") or soup.find("main") or soup
    time_tag = container.find("time", attrs={"datetime": True})
    if time_tag:
        return _parse_date_candidate(str(time_tag["datetime"]))
    return None


def _preserve_graphic_text(soup: BeautifulSoup) -> None:
    """Keep source labels and descriptions in DOM order without inferring values."""
    for graphic in list(soup.find_all(["svg", "canvas"])):
        if graphic.parent is None or graphic.find_parent(["svg", "canvas"]):
            continue
        if graphic.get("role") != "img" and graphic.find_parent("figure") is None:
            graphic.decompose()
            continue
        labels = [str(graphic.get("aria-label", ""))]
        for attr in ("aria-labelledby", "aria-describedby"):
            for ref_id in str(graphic.get(attr, "")).split():
                ref = soup.find(id=ref_id)
                if ref is not None:
                    labels.append(ref.get_text(" ", strip=True))
        if graphic.name == "svg":
            labels.extend(node.get_text(" ", strip=True) for node in graphic.find_all(["title", "desc", "text"]))
        else:
            labels.append(graphic.get_text(" ", strip=True))
        replacement = soup.new_tag("axiom-graphic")
        replacement.string = "\n".join(dict.fromkeys(filter(None, map(_clean_inline, labels))))
        graphic.replace_with(replacement)


def _message_heading(node: Tag, number: int) -> str:
    author_tag = node.select_one('[itemprop="author"], [rel="author"]')
    author = author_tag.get_text(" ", strip=True) if author_tag else ""
    time_tag = node.find("time")
    timestamp = ""
    if time_tag is not None:
        timestamp = str(time_tag.get("datetime") or time_tag.get_text(" ", strip=True))
    return " · ".join(filter(None, (f"Message {number}", _clean_inline(author)[:100], timestamp[:60])))


def _message_text(node: Tag, message_headings: dict[int, str]) -> str:
    fragments: list[str] = []
    for child in node.children:
        if isinstance(child, NavigableString):
            if text := _clean_inline(str(child)):
                fragments.append(text)
        elif isinstance(child, Tag) and id(child) not in message_headings:
            if text := _message_text(child, message_headings):
                fragments.append(text)
    separator = "\n" if node.name in _BLOCK_TAGS else " "
    return separator.join(fragments)


def _table_to_block(table: Tag) -> DocumentBlock | None:
    headers: list[str] = []
    rows: list[tuple[str, ...]] = []
    thead = table.find("thead")
    if thead:
        tr = thead.find("tr")
        if tr:
            headers = [_clean_inline(cell.get_text(" ", strip=True)) for cell in tr.find_all(["th", "td"])]
    for tr in table.find_all("tr"):
        if thead and tr.find_parent("thead") is not None:
            continue
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        vals = tuple(_clean_inline(c.get_text(" ", strip=True)) for c in cells)
        if not any(vals):
            continue
        if not headers and all(c.name == "th" for c in cells):
            headers = list(vals)
            continue
        rows.append(vals)
    if not headers and not rows:
        return None
    md_lines: list[str] = []
    col_count = max([len(headers), *(len(r) for r in rows)]) if (headers or rows) else 0
    if headers:
        padded = list(headers) + [""] * (col_count - len(headers))
        md_lines.append("| " + " | ".join(padded) + " |")
        md_lines.append("| " + " | ".join("---" for _ in padded) + " |")
    for row in rows:
        padded = list(row) + [""] * (col_count - len(row))
        md_lines.append("| " + " | ".join(padded) + " |")
    return DocumentBlock(
        kind="table",
        text="\n".join(md_lines),
        headers=tuple(headers),
        rows=tuple(rows),
    )


def _code_to_block(pre: Tag) -> DocumentBlock | None:
    code_el = pre.find("code")
    lang = ""
    if code_el:
        classes = code_el.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        for cls in classes:
            m = re.match(r"^(?:language|lang)-([\w+-]+)$", cls, re.I)
            if m:
                lang = m.group(1).lower()
                break
    raw_code = pre.get_text()
    raw_code = raw_code.strip("\n")
    if not raw_code.strip():
        return None
    fenced = f"```{lang}\n{raw_code}\n```"
    return DocumentBlock(kind="code", text=fenced, language=lang)


def _list_to_block(list_tag: Tag) -> DocumentBlock | None:
    items: list[str] = []
    for idx, li in enumerate(list_tag.find_all("li", recursive=False), 1):
        txt = _clean_inline(li.get_text(" ", strip=True))
        if not txt:
            continue
        prefix = f"{idx}." if list_tag.name == "ol" else "-"
        items.append(f"{prefix} {txt}")
    if not items:
        return None
    return DocumentBlock(kind="list", text="\n".join(items))


def _extract_links(root: Tag, base_url: str, *, max_links: int = 80) -> tuple[ExtractedLink, ...]:
    seen: set[str] = set()
    links: list[ExtractedLink] = []
    for a in root.find_all("a", href=True):
        href = str(a.get("href", "")).strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        resolved = normalize_url(urljoin(base_url, href))
        if not resolved or resolved in seen:
            continue
        seen.add(resolved)
        text = _clean_inline(a.get_text(" ", strip=True))[:160]
        parent_txt = _clean_inline(a.parent.get_text(" ", strip=True))[:220] if a.parent else ""
        links.append(ExtractedLink(url=resolved, text=text or resolved, context=parent_txt))
        if len(links) >= max_links:
            break
    return tuple(links)


def _parse_plain_text(url: str, text: str) -> ParsedDocument:
    lines = [line.rstrip() for line in text.splitlines()]
    blocks: list[DocumentBlock] = []
    para_buf: list[str] = []
    title = urlsplit(url).path.rsplit("/", 1)[-1] or urlsplit(url).hostname or "Document"

    def flush_para():
        if para_buf:
            content = "\n".join(para_buf).strip()
            if content:
                blocks.append(DocumentBlock(kind="paragraph", text=content))
            para_buf.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_para()
            continue
        heading_match = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading_match:
            flush_para()
            lvl = len(heading_match.group(1))
            htxt = heading_match.group(2).strip()
            if lvl == 1 and title == (urlsplit(url).path.rsplit("/", 1)[-1] or urlsplit(url).hostname or "Document"):
                title = htxt[:300]
            blocks.append(DocumentBlock(kind="heading", text=htxt, level=lvl))
            continue
        para_buf.append(line)
    flush_para()
    version_hints = tuple(sorted(versions_in(f"{url} {title}")))
    return ParsedDocument(
        url=url,
        title=title[:300],
        blocks=tuple(blocks),
        links=(),
        published_date=None,
        versions=version_hints,
        hidden_segments=(),
    )


def parse_document(url: str, body: str, *, content_type: str = "text/html") -> ParsedDocument:
    """Parse HTML or plain text into structured blocks, links, dates, and hidden text."""
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype and ctype not in {"text/html", "application/xhtml+xml", "text/xml", "application/xml"}:
        return _parse_plain_text(url, body or "")

    soup = BeautifulSoup(body or "", "lxml")
    published_date = _extract_published_date(soup)

    # Extract title before decomposing tags
    title = ""
    if soup.title and soup.title.string:
        title = _clean_inline(soup.title.string)
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = _clean_inline(h1.get_text(" ", strip=True))
    if not title:
        title = urlsplit(url).hostname or url

    # Collect HTML comments for injection screening, then remove them from DOM
    hidden_segments: list[str] = []
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment_text = _clean_inline(str(comment))
        if len(comment_text) >= 12:
            hidden_segments.append(comment_text[:2000])
        comment.extract()

    # Remove non-content elements (scripts, styles, SVG, etc.)
    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()

    # Prefer main content container when it holds meaningful text
    full_body = soup.body or soup

    # Collect and strip hidden DOM elements BEFORE extracting visible blocks
    for tag in list(full_body.find_all(True)):
        if tag.parent is None:
            continue
        if _is_hidden_tag(tag):
            htxt = _clean_inline(tag.get_text(" ", strip=True))
            if htxt:
                hidden_segments.append(htxt[:2000])
            tag.decompose()

    _preserve_graphic_text(soup)
    links = _extract_links(full_body, url)
    message_nodes = full_body.select(_MESSAGE_SELECTOR)
    message_headings = {id(node): _message_heading(node, idx) for idx, node in enumerate(message_nodes, 1)}
    message_containers = {id(parent) for node in message_nodes for parent in node.parents}
    root = None
    selectors = ("main", '[role="main"]') if message_nodes else ("main", "article", '[role="main"]')
    for candidate_selector in selectors:
        found = full_body.select_one(candidate_selector)
        if found and len(_clean_inline(found.get_text(" ", strip=True))) >= 60:
            root = found
            break
    if root is None:
        root = full_body
        # Remove obvious boilerplate chrome only when falling back to full body
        for chrome in list(root.find_all(_CHROME_TAGS)):
            if chrome.parent is None:
                continue
            chrome_text = _clean_inline(chrome.get_text(" ", strip=True))
            if chrome.find_parent(["article", "figure"]) or chrome.find_parent(attrs={"role": "log"}):
                continue
            if len(chrome_text) < 500 or chrome.name == "nav":
                chrome.decompose()

    blocks: list[DocumentBlock] = []

    def walk(node: Tag | NavigableString) -> None:
        if isinstance(node, NavigableString):
            return
        if not isinstance(node, Tag):
            return
        name = (node.name or "").lower()
        if id(node) in message_headings:
            heading = message_headings[id(node)]
            text = _message_text(node, message_headings)
            if text:
                blocks.extend((
                    DocumentBlock(kind="heading", text=heading, level=6),
                    DocumentBlock(kind="paragraph", text=f"{heading}\n{text}"),
                ))
            for child in node.find_all(True, recursive=False):
                if id(child) in message_containers or id(child) in message_headings:
                    walk(child)
            return
        if name == "axiom-graphic":
            if node.string:
                blocks.append(DocumentBlock(kind="paragraph", text=str(node.string)))
            return
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            txt = _clean_inline(node.get_text(" ", strip=True))
            if txt:
                blocks.append(DocumentBlock(kind="heading", text=txt, level=int(name[1])))
            return
        if name == "pre":
            blk = _code_to_block(node)
            if blk:
                blocks.append(blk)
            return
        if name == "table":
            blk = _table_to_block(node)
            if blk:
                blocks.append(blk)
            return
        if name in {"ul", "ol"} and id(node) not in message_containers:
            # Skip tiny nav-like nested link lists only if already inside another list
            blk = _list_to_block(node)
            if blk:
                blocks.append(blk)
            return
        if name in {"p", "blockquote", "dd", "dt", "figcaption"}:
            # Check if a paragraph wraps nested block elements
            if node.find(["pre", "table", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"]):
                for child in node.children:
                    walk(child)
                return
            txt = _clean_inline(node.get_text(" ", strip=True))
            if txt:
                blocks.append(DocumentBlock(kind="paragraph", text=txt))
            return
        # Walk semantic blocks and containers that carry discussion messages.
        def is_block(child):
            return isinstance(child, Tag) and (
                child.name in _BLOCK_TAGS or id(child) in message_containers or id(child) in message_headings
            )

        if any(is_block(child) for child in node.children):
            text_run: list[str] = []
            for ch in node.children:
                if is_block(ch):
                    if text_run:
                        joined = _clean_inline(" ".join(text_run))
                        if joined:
                            blocks.append(DocumentBlock(kind="paragraph", text=joined))
                        text_run.clear()
                    walk(ch)
                elif isinstance(ch, (NavigableString, Tag)):
                    txt = _clean_inline(ch.get_text(" ", strip=True) if isinstance(ch, Tag) else str(ch))
                    if txt:
                        text_run.append(txt)
            if text_run:
                joined = _clean_inline(" ".join(text_run))
                if joined:
                    blocks.append(DocumentBlock(kind="paragraph", text=joined))
        else:
            txt = _clean_inline(node.get_text(" ", strip=True))
            if txt:
                blocks.append(DocumentBlock(kind="paragraph", text=txt))

    walk(root)

    # Fallback if DOM contained no structured blocks
    if not blocks:
        fallback = _clean_inline(root.get_text(" ", strip=True))
        if fallback:
            blocks.append(DocumentBlock(kind="paragraph", text=fallback))

    headings_text = " ".join(b.text for b in blocks if b.kind == "heading")
    version_hints = tuple(sorted(versions_in(f"{url} {title} {headings_text}")))

    return ParsedDocument(
        url=url,
        title=title[:300],
        blocks=tuple(blocks),
        links=links,
        published_date=published_date,
        versions=version_hints,
        hidden_segments=tuple(hidden_segments[:30]),
    )
