"""Bounded candidate discovery and normalization."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from itertools import islice
from time import monotonic
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit


MAX_CANDIDATES = 60


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    snippet: str = ""
    headings: tuple[str, ...] = ()
    published_at: date | None = None
    versions: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    source_kind: str = ""
    popularity: int = 0


class DiscoveryBlocked(Exception):
    """The configured access policy forbids the search."""


class Discovery(Protocol):
    def __call__(
        self, query: str, *, search_url: str | None,
        account: Mapping[str, str] | None, deadline: float,
    ) -> Iterable[Candidate]: ...


def normalize_url(value: str) -> str | None:
    if not isinstance(value, str) or len(value) > 4096:
        return None
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            return None
        host = parts.hostname
        if ":" in host:
            host = f"[{host}]"
        if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
            host += f":{port}"
        return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))
    except ValueError:
        return None


def normalize_candidates(items: Iterable[Candidate]) -> list[Candidate]:
    unique: dict[str, Candidate] = {}
    fingerprints: dict[tuple, str] = {}
    for item in islice(items, MAX_CANDIDATES):
        if not isinstance(item, Candidate) or not (url := normalize_url(item.url)):
            continue
        title = item.title[:300].strip() if isinstance(item.title, str) else ""
        snippet = item.snippet[:6000].strip() if isinstance(item.snippet, str) else ""
        headings = tuple(h[:300] for h in item.headings[:20] if isinstance(h, str)) if isinstance(item.headings, tuple) else ()
        versions = tuple(v[:50] for v in item.versions[:20] if isinstance(v, str)) if isinstance(item.versions, tuple) else ()
        links = tuple(link for link in item.links[:12] if normalize_url(link)) if isinstance(item.links, tuple) else ()
        published = item.published_at if type(item.published_at) is date else None
        candidate = replace(item, url=url, title=title, snippet=snippet, headings=headings,
                            versions=versions, links=links, published_at=published)
        if url in unique:
            continue
        # Restrict content deduplication to the same path and query because these
        # can distinguish versions even when boilerplate snippets are identical.
        parts = urlsplit(url)
        key = (title.casefold(), snippet.casefold(), headings, versions, published, parts.path, parts.query)
        if len(snippet) >= 80 and key in fingerprints:
            continue
        fingerprints[key] = url
        unique[url] = candidate
    return list(unique.values())


@dataclass(frozen=True)
class DiscoveryRouter:
    public: Discovery
    site: Discovery | None = None

    def __call__(self, query, *, search_url, account, deadline):
        if monotonic() >= deadline:
            return ()
        if search_url is not None:
            if self.site is None:
                raise DiscoveryBlocked
            return self.site(query, search_url=search_url, account=account, deadline=deadline)
        return self.public(query, search_url=None, account=None, deadline=deadline)
