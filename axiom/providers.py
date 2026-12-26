"""Public discovery through the documented MediaWiki Action API."""

from html import unescape
import json
import re
from time import monotonic
from urllib.parse import quote

import httpx

from axiom.discovery import Candidate


class WikipediaDiscovery:
    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    def __call__(self, query, *, search_url, account, deadline):
        timeout = min(4.0, deadline - monotonic())
        if timeout <= 0 or search_url is not None or account is not None:
            return ()
        try:
            with self.client.stream(
                "GET", "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": query,
                        "srnamespace": 0, "srlimit": 20, "format": "json", "maxlag": 5},
                headers={"User-Agent": self.user_agent},
                follow_redirects=False, timeout=timeout,
            ) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=16384):
                    if monotonic() >= deadline or len(body) + len(chunk) > 256 * 1024:
                        raise TimeoutError("Public search response exceeded its budget")
                    body.extend(chunk)
            payload = json.loads(body)
            rows = payload["query"]["search"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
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
