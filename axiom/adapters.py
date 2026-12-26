"""Member 2 adapters implementing Member 1's Discovery and FollowLink protocols."""

from collections.abc import Mapping
from datetime import date
import json
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from axiom.browser.http_fetcher import FetchBlockedError, FetchNotFoundError
from axiom.browser.security import same_origin
from axiom.discovery import Candidate, DiscoveryBlocked, MAX_CANDIDATES, normalize_url
from axiom.service import WebPipeline


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _build_query_url(base_url: str, param_name: str, query: str) -> str:
    parts = urlsplit(base_url)
    # Replace only the submitted field. Some indexes use repeated filters.
    params = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
              if key != param_name]
    params.append((param_name, query))
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(params), ""))


def _extract_candidates_from_json(raw_json: str, base_url: str) -> list[Candidate]:
    try:
        payload = json.loads(raw_json)
    except ValueError:
        return []
    rows = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    candidates: list[Candidate] = []
    for row in rows[:MAX_CANDIDATES]:
        if not isinstance(row, dict):
            continue
        raw_url = row.get("url") or row.get("href") or row.get("link")
        if not isinstance(raw_url, str):
            continue
        resolved = normalize_url(urljoin(base_url, raw_url))
        if not resolved:
            continue
        title = str(row.get("title") or row.get("name") or resolved)[:300]
        snippet = str(row.get("snippet") or row.get("description") or row.get("summary") or "")[:6000]
        pub = _parse_iso_date(row.get("date") or row.get("published_at"))
        candidates.append(Candidate(url=resolved, title=title, snippet=snippet, published_at=pub))
    return candidates


def _extract_candidates_from_html(html_text: str, base_url: str) -> list[Candidate]:
    soup = BeautifulSoup(html_text, "lxml")
    candidates: list[Candidate] = []
    seen: set[str] = set()

    # Prefer structured result containers (<article>, <li>, .result) if present
    containers = soup.select("article, .result, .search-result, main li")
    nodes = containers if containers else soup.find_all("a", href=True)

    for node in nodes:
        if node.name == "a":
            anchor = node
            container = node.parent
        else:
            anchor = node.find("a", href=True)
            container = node
        if anchor is None:
            continue
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        resolved = normalize_url(urljoin(base_url, href))
        if not resolved or resolved in seen:
            continue
        if not same_origin(resolved, base_url):
            continue
        seen.add(resolved)
        title = " ".join(anchor.get_text(" ", strip=True).split())[:300]
        snippet = ""
        if container is not None:
            snippet = " ".join(container.get_text(" ", strip=True).split())[:1000]
        if not title:
            title = resolved
        candidates.append(Candidate(url=resolved, title=title, snippet=snippet))
        if len(candidates) >= MAX_CANDIDATES:
            break
    return candidates


class SafeSiteDiscovery:
    """Implements Member 1's Discovery protocol for generated/authorized test sites.

    Uses the exact supplied `search_url`, keeps credentials strictly scoped to
    its origin, validates all redirects, and respects the monotonic deadline.
    """

    def __init__(self, pipeline: WebPipeline):
        self.pipeline = pipeline

    def __call__(
        self,
        query: str,
        *,
        search_url: str | None,
        account: Mapping[str, str] | None,
        deadline: float,
    ) -> list[Candidate]:
        if not search_url:
            return []
        if monotonic() >= deadline:
            return []
        normalized_search = normalize_url(search_url)
        if not normalized_search:
            raise DiscoveryBlocked("Invalid search URL.")

        try:
            # First probe the exact search URL (supports form discovery and direct JSON/HTML lists).
            landing = self.pipeline.fetcher.fetch(
                normalized_search,
                account=account,
                deadline=deadline,
                auth_scope_url=normalized_search,
            )
        except FetchBlockedError as exc:
            raise DiscoveryBlocked(str(exc)) from exc
        except (FetchNotFoundError, TimeoutError, OSError):
            return []

        if landing.login_required:
            raise DiscoveryBlocked("Search endpoint requires authentication.")

        ctype = (landing.content_type or "").lower()
        candidates: list[Candidate] = []
        if "json" in ctype:
            candidates = _extract_candidates_from_json(landing.body, landing.final_url)

        if not candidates and "html" in ctype:
            # Try query-param submission against the discovered search form input name (default: q)
            soup = BeautifulSoup(landing.body, "lxml")
            param_name = "q"
            target_action = landing.final_url
            for form in soup.find_all("form"):
                search_input = form.find(
                    "input",
                    attrs={"type": lambda t: (t or "text").lower() in {"search", "text"}},
                )
                if search_input and search_input.get("name"):
                    param_name = str(search_input["name"])
                    action = form.get("action")
                    if action:
                        candidate_action = normalize_url(urljoin(landing.final_url, str(action)))
                        if candidate_action and same_origin(candidate_action, normalized_search):
                            target_action = candidate_action
                    break

            search_target = _build_query_url(target_action, param_name, query)
            if search_target != landing.final_url and monotonic() < deadline:
                try:
                    results_page = self.pipeline.fetcher.fetch(
                        search_target,
                        account=account,
                        deadline=deadline,
                        auth_scope_url=normalized_search,
                    )
                    if not results_page.login_required:
                        if "json" in (results_page.content_type or "").lower():
                            candidates = _extract_candidates_from_json(
                                results_page.body, results_page.final_url
                            )
                        else:
                            candidates = _extract_candidates_from_html(
                                results_page.body, results_page.final_url
                            )
                except (FetchBlockedError, FetchNotFoundError, TimeoutError, OSError):
                    pass

            if not candidates:
                candidates = _extract_candidates_from_html(landing.body, landing.final_url)

        # Always keep the exact search page itself as a fallback only if it has meaningful links
        return candidates[:MAX_CANDIDATES]


class SafeFollowLink:
    """Implements Member 1's FollowLink protocol for bounded multi-hop expansion."""

    def __init__(self, pipeline: WebPipeline):
        self.pipeline = pipeline

    def __call__(
        self,
        url: str,
        *,
        search_url: str | None,
        account: Mapping[str, str] | None,
        deadline: float,
    ) -> Candidate | None:
        if monotonic() >= deadline:
            return None
        normalized = normalize_url(url)
        if not normalized:
            return None
        if account is not None:
            if not search_url or not same_origin(normalized, search_url):
                raise DiscoveryBlocked("Refusing to follow cross-origin link with account.")
        try:
            snap = self.pipeline.get_snapshot(
                normalized,
                account=account,
                auth_scope_url=search_url if account else None,
                deadline=deadline,
            )
        except FetchBlockedError as exc:
            raise DiscoveryBlocked(str(exc)) from exc
        except (FetchNotFoundError, TimeoutError, OSError):
            return None
        if snap.login_required:
            return None
        if account is not None and search_url and not same_origin(snap.final_url, search_url):
            raise DiscoveryBlocked("Cross-origin redirect blocked for credentialed link.")
        headings = tuple(sl.title for sl in snap.slices[:15])
        snippet = " ".join(sl.text for sl in snap.slices[:3])[:4000]
        outgoing = tuple(lk["url"] for lk in snap.links[:20] if isinstance(lk.get("url"), str))
        return Candidate(
            url=snap.final_url,
            title=snap.title or snap.final_url,
            snippet=snippet,
            headings=headings,
            published_at=_parse_iso_date(snap.published_date),
            versions=snap.versions,
            links=outgoing,
        )
