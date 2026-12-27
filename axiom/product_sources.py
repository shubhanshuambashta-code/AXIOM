"""Discover official product and launch pages from registered public sitemaps."""

import re
from time import monotonic
from urllib.parse import urlsplit

import httpx
from lxml import etree

from axiom.discovery import Candidate, normalize_url
from axiom.providers import public_bytes

_OPPO_MODEL = re.compile(r"\boppo\s+([a-z]{1,5}\d[a-z0-9]{0,10})\b", re.I)
_OPPO_HOST = "www.oppo.com"
_APPLE_IPHONE = re.compile(r"\biphone\s+(\d{1,2}[a-z]?(?:\s+(?:pro\s+max|pro|plus|mini))?)\b", re.I)
_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


class ManufacturerDiscovery:
    """Look up OPPO and iPhone model identifiers in official public sitemaps."""

    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    @staticmethod
    def matches(query: str) -> bool:
        return bool(_OPPO_MODEL.search(query) or _APPLE_IPHONE.search(query))

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None:
            return ()
        match = _OPPO_MODEL.search(query)
        if not match:
            apple = _APPLE_IPHONE.search(query)
            return self._apple_specs(apple[1], deadline) if apple else ()
        model = match[1].lower()
        model_token = re.compile(rf"(?<![a-z0-9]){re.escape(model)}(?![a-z0-9])")
        rows = []
        equivalents: set[str] = set()
        end = min(deadline, monotonic() + 5)
        for region in ("en", "in"):
            if monotonic() >= end:
                break
            try:
                urls = self._sitemap(f"https://{_OPPO_HOST}/{region}/sitemap.xml", end)
            except (TimeoutError, etree.XMLSyntaxError):
                continue
            for url in urls:
                parts = urlsplit(url)
                path = parts.path.lower().strip("/")
                if not path.startswith(f"{region}/") or not model_token.search(path):
                    continue
                if path.startswith(f"{region}/newsroom/press/"):
                    kind = "launch announcement"
                    variant = " 5G" if re.search(r"\b5g\b", path) else ""
                    priority = 1
                elif path.startswith(f"{region}/smartphones/") and path.endswith("/specs"):
                    variant = " 5G" if re.search(r"\b5g\b", path) else ""
                    kind = "specifications"
                    priority = 0 if not variant else 2
                else:
                    continue
                key = kind + variant
                if key in equivalents:
                    continue
                equivalents.add(key)
                rows.append((priority, Candidate(
                    url, f"OPPO {model.upper()}{variant} {kind}",
                    "Official manufacturer product information.",
                    source_kind="manufacturer",
                )))
        return [item for _, item in sorted(rows, key=lambda entry: entry[0])]


    def _apple_specs(self, model: str, deadline: float) -> tuple[Candidate, ...]:
        slug = "iphone-" + "-".join(model.lower().split())
        specs_path = f"/{slug}/specs"
        try:
            urls = self._sitemap("https://www.apple.com/sitemap.xml", min(deadline, monotonic() + 5))
        except (TimeoutError, etree.XMLSyntaxError):
            return ()
        for url in urls:
            if urlsplit(url).path.rstrip("/").lower() == specs_path:
                return (Candidate(url, f"Apple iPhone {model} specifications",
                                  "Official manufacturer product information.", source_kind="manufacturer"),)
        return ()

    def _sitemap(self, endpoint: str, deadline: float) -> tuple[str, ...]:
        data = public_bytes(self.client, endpoint, {}, self.user_agent, deadline)
        root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))
        host = urlsplit(endpoint).netloc
        urls = []
        for loc in root.iterfind(f"{_SITEMAP_NS}url/{_SITEMAP_NS}loc"):
            if url := normalize_url(loc.text or ""):
                parts = urlsplit(url)
                if parts.scheme == "https" and parts.netloc == host and not parts.query:
                    urls.append(url)
        return tuple(urls)
