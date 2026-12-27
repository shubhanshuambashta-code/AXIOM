"""Public discovery through the documented MediaWiki Action API."""

from html import unescape
from datetime import date
from concurrent.futures import ThreadPoolExecutor, wait
import json
import re
from time import monotonic
from typing import Protocol
from urllib.parse import quote

import httpx

from axiom.discovery import Candidate, Discovery, normalize_url


def public_bytes(client, url, params, user_agent, deadline, *,
                max_bytes=256 * 1024, empty_on_not_found=False, extra_headers=None):
    timeout = min(6.0, deadline - monotonic())
    if timeout <= 0:
        raise TimeoutError("Public search deadline elapsed")
    try:
        with client.stream(
            "GET", url, params=params,
            headers={"User-Agent": user_agent, **(extra_headers or {})},
            follow_redirects=False, timeout=timeout,
        ) as response:
            if empty_on_not_found and response.status_code == 404:
                return b"{}"
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=16384):
                if monotonic() >= deadline or len(body) + len(chunk) > max_bytes:
                    raise TimeoutError("Public search response exceeded its budget")
                body.extend(chunk)
        return bytes(body)
    except httpx.HTTPError as error:
        raise TimeoutError("Public search unavailable") from error


def public_json(client, url, params, user_agent, deadline, **options):
    try:
        return json.loads(public_bytes(client, url, params, user_agent, deadline, **options))
    except ValueError as error:
        raise TimeoutError("Public search unavailable") from error


class ScholarlyDiscovery:
    """Search publisher-deposited Crossref metadata and return DOI links."""

    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None:
            return ()
        doi_match = re.search(r"\b10\.\d{4,9}/[\w.();+:/-]+", query, re.I)
        if doi_match:
            identifier = quote(doi_match[0].rstrip("."), safe="/")
            payload = public_json(self.client, f"https://api.crossref.org/works/{identifier}",
                                  {}, self.user_agent, deadline)
            rows = [payload.get("message", {})]
        else:
            title_query = re.sub(r"\s+(paper|article|study)$", "", query, flags=re.I)
            payload = public_json(self.client, "https://api.crossref.org/works", {
                "query.title": title_query[:500], "rows": 8,
                "select": "DOI,title,container-title,published",
            }, self.user_agent, deadline)
            rows = payload.get("message", {}).get("items", [])
        candidates = []
        for row in rows[:12]:
            if not isinstance(row, dict):
                continue
            doi = row.get("DOI", "")
            titles = row.get("title") or []
            if not isinstance(doi, str) or not doi.startswith("10.") or not titles:
                continue
            try:
                parts = row["published"]["date-parts"][0]
                published = date(*parts) if len(parts) == 3 else None
            except (IndexError, KeyError, ValueError, TypeError):
                published = None
            context = row.get("container-title") or []
            abstract = row.get("abstract") or ""
            candidates.append(Candidate(
                "https://doi.org/" + quote(doi, safe="/"), titles[0],
                unescape(re.sub(r"<[^>]*>", " ", abstract)) if isinstance(abstract, str) else "",
                (doi, *context[:2]), published, source_kind="scholarly",
            ))
        return candidates


class RepositoryDiscovery:
    """Discover original software repositories using the documented GitHub API."""

    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None:
            return ()
        terms = re.findall(r"[\w.-]+", query.casefold())
        guides = {"release", "releases", "notes", "repository", "github", "library",
                  "package", "version", "latest", "official", "documentation", "docs",
                  "of", "the", "in", "where", "is", "find", "for", "what", "stable"}
        terms = [term for term in terms if term not in guides and not re.match(r"^v?\d", term)]
        if not terms:
            return ()
        payload = public_json(self.client, "https://api.github.com/search/repositories", {
            "q": " ".join(terms[:5]) + " in:name,description fork:false", "per_page": 8,
        }, self.user_agent, deadline)
        candidates = []
        for row in payload.get("items", [])[:8]:
            if not isinstance(row, dict):
                continue
            url = normalize_url(row.get("html_url"))
            if not url or not url.startswith("https://github.com/") or row.get("fork"):
                continue
            homepage = normalize_url(row.get("homepage"))
            candidates.append(Candidate(url, row.get("full_name"), row.get("description") or "",
                                        headings=(url.rsplit("/", 1)[-1],),
                                        links=(homepage,) if homepage else (),
                                        source_kind="repository", popularity=row.get("stargazers_count", 0)))
        return candidates


class WebDiscovery:
    """Optional broader discovery through Brave's documented search API."""

    def __init__(self, client: httpx.Client, user_agent: str, key: str):
        self.client = client
        self.user_agent = user_agent
        self._key = key

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None:
            return ()
        data = public_json(
            self.client, "https://api.search.brave.com/res/v1/web/search",
            {"q": query[:400], "count": 8, "text_decorations": "false", "result_filter": "web"},
            self.user_agent, deadline, extra_headers={"X-Subscription-Token": self._key},
        )
        candidates = []
        for row in data.get("web", {}).get("results", [])[:8]:
            if isinstance(row, dict) and (url := normalize_url(row.get("url"))):
                candidates.append(Candidate(url, row.get("title", ""), row.get("description", "")))
        return candidates


class ScopedIndex(Discovery, Protocol):
    def matches(self, query: str) -> bool: ...


class PublicDiscovery:
    """Search Wikipedia and, when relevant, one public specialist index."""

    def __init__(self, general: Discovery, scholarly: Discovery, software: Discovery, *,
                 regulatory: Discovery | None = None, packages: Discovery | None = None,
                 manufacturer: ScopedIndex | None = None, web: Discovery | None = None,
                 documentation: ScopedIndex | None = None):
        self.general = general
        self.scholarly = scholarly
        self.software = software
        self.regulatory = regulatory
        self.packages = packages
        self.manufacturer = manufacturer
        self.web = web
        self.documentation = documentation

    def __call__(self, query, *, search_url, account, deadline):
        from axiom.primary_sources import PACKAGE, REGULATORY_QUERY

        providers = [self.general]
        if self.web:
            providers.append(self.web)
        if self.documentation and self.documentation.matches(query):
            providers.insert(0, self.documentation)
        if self.manufacturer and self.manufacturer.matches(query):
            providers.insert(0, self.manufacturer)
        if self.regulatory and REGULATORY_QUERY.search(query):
            providers.append(self.regulatory)
        elif self.packages and PACKAGE.search(query):
            providers.append(self.packages)
        elif re.search(r"\b(doi|paper|study|proceedings|journal|author|research|published)\b|10\.\d{4,}/",
                     query, re.I):
            providers.append(self.scholarly)
        elif re.search(r"\b(github|repository|package|library|versions?|releases?|docs|documentation)\b",
                       query, re.I):
            providers.append(self.software)
        # Providers run concurrently. Each has its own socket and response budgets. Each provider enforces its
        # own socket and response budgets even if its result arrives too late.
        pool = ThreadPoolExecutor(max_workers=len(providers))
        futures = [pool.submit(provider, query, search_url=search_url, account=account,
                               deadline=deadline) for provider in providers]
        try:
            done, _ = wait(futures, timeout=max(0, deadline - monotonic()))
            rows = []
            failures = 0
            for future in futures:
                if future not in done:
                    failures += 1
                    continue
                try:
                    rows.extend(future.result())
                except (TimeoutError, OSError, ValueError, TypeError, AttributeError):
                    failures += 1
            if failures == len(futures):
                raise TimeoutError("No public provider responded")
            return rows
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


class WikipediaDiscovery:
    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None:
            return ()
        try:
            payload = public_json(self.client, "https://en.wikipedia.org/w/api.php",
                                  {"action": "query", "list": "search", "srsearch": query[:1000],
                                   "srnamespace": 0, "srlimit": 20, "format": "json", "maxlag": 5},
                                  self.user_agent, deadline)
            rows = payload["query"]["search"]
        except (KeyError, TypeError) as error:
            raise TimeoutError("Public search unavailable") from error
        if not isinstance(rows, list):
            return ()
        candidates = []
        for row in rows[:20]:
            if not isinstance(row, dict) or not isinstance(row.get("title"), str):
                continue
            title = row["title"]
            snippet = row.get("snippet")
            page = quote(title.replace(" ", "_"), safe="")
            candidates.append(Candidate(
                f"https://en.wikipedia.org/wiki/{page}", title,
                unescape(re.sub(r"<[^>]*>", "", snippet)) if isinstance(snippet, str) else "",
            ))
        return candidates
