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
_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


class ManufacturerDiscovery:
    """Look up OPPO model identifiers using its English-language public sitemaps."""

    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    @staticmethod
    def matches(query: str) -> bool:
        return _OPPO_MODEL.search(query) is not None

    def __call__(self, query, *, search_url, account, deadline):
        match = _OPPO_MODEL.search(query)
        if not match or search_url is not None or account is not None:
            return ()
        model = match[1].lower()
        model_token = re.compile(rf"(?<![a-z0-9]){re.escape(model)}(?![a-z0-9])")
        rows = []
        equivalents: set[str] = set()
        end = min(deadline, monotonic() + 5)
        for region in ("en", "in"):
            if monotonic() >= end:
                break
            try:
                xml = public_bytes(self.client, f"https://{_OPPO_HOST}/{region}/sitemap.xml",
                                   {}, self.user_agent, end)
                root = etree.fromstring(xml, parser=etree.XMLParser(resolve_entities=False, no_network=True))
            except (TimeoutError, etree.XMLSyntaxError):
                continue
            for raw in root.iterfind(f"{_SITEMAP_NS}url/{_SITEMAP_NS}loc"):
                url = normalize_url(raw.text or "")
                if not url:
                    continue
                parts = urlsplit(url)
                if parts.scheme != "https" or parts.netloc != _OPPO_HOST or parts.query:
                    continue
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
