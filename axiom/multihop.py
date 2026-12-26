"""Optional link expansion through Member 2's scoped candidate fetcher."""

from collections.abc import Mapping
from time import monotonic
from typing import Protocol
from urllib.parse import urlsplit

from axiom.discovery import Candidate, DiscoveryBlocked, normalize_url
from axiom.ranking import tokenize


class FollowLink(Protocol):
    def __call__(self, url: str, *, search_url: str | None,
                 account: Mapping[str, str] | None, deadline: float) -> Candidate | None: ...


def expand(query, initial, fetch: FollowLink, *, search_url, account, deadline,
           max_requests=4, max_depth=2):
    """Fetch only links reported by discovery and approved by the shared fetcher."""
    visited = {doc.url for doc in initial}
    terms = set(tokenize(query))
    queue = [(link, 1) for doc in initial[:4] for link in doc.links[:12] if isinstance(link, str)]
    found = []
    requests = 0
    scope_url = normalize_url(search_url) if account is not None else None
    if account is not None and scope_url is None:
        return []
    scope = urlsplit(scope_url)[:2] if scope_url else None
    while queue and requests < max_requests and monotonic() < deadline:
        queue.sort(key=lambda item: (item[1], -len(terms.intersection(tokenize(item[0])))))
        href, depth = queue.pop(0)
        url = normalize_url(href)
        if url is None or url in visited:
            continue
        if scope and urlsplit(url)[:2] != scope:
            continue
        visited.add(url)
        requests += 1
        try:
            doc = fetch(href, search_url=search_url, account=account, deadline=deadline)
        except (TimeoutError, OSError, DiscoveryBlocked):
            continue
        if not isinstance(doc, Candidate):
            continue
        resolved_url = normalize_url(doc.url)
        if not resolved_url or (resolved_url != url and resolved_url in visited):
            continue
        if scope and urlsplit(resolved_url)[:2] != scope:
            continue
        visited.add(resolved_url)
        found.append(doc)
        if depth < max_depth:
            queue.extend((link, depth + 1) for link in doc.links[:12] if isinstance(link, str))
    return found
