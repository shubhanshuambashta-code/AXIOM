"""Official US rulemaking documents and Python distribution metadata."""

from datetime import date
import re
from urllib.parse import quote

from axiom.discovery import Candidate, normalize_url
from axiom.providers import public_json


REGULATORY_QUERY = re.compile(
    r"\b(federal register|rulemaking|final rule|proposed rule|public inspection|\d+\s+cfr)\b", re.I
)
VERSION_PATTERN = r"\d+(?:\.\d+){1,3}(?:rc\d+|b\d+|a\d+)?"
PACKAGE = re.compile(
    r"\bPyPI\s+(?:package\s+)?([A-Za-z0-9][A-Za-z0-9_.-]*[A-Za-z0-9]|[A-Za-z0-9])"
    rf"|\b([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\s+v?{VERSION_PATTERN})?(?:\s+release)?\s+(?:on\s+PyPI|PyPI|Python package)\b", re.I
)
RELEASE_VERSION = re.compile(rf"\b(?:v(?:ersion)?\s*)?({VERSION_PATTERN})\b", re.I)


class FederalRegisterDiscovery:
    def __init__(self, client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None:
            return ()
        # Keep legal citations and names, while dropping the index name itself.
        terms = re.sub(r"\bFederal Register\b", "", query, flags=re.I).strip()
        if not terms:
            return ()
        payload = public_json(self.client, "https://www.federalregister.gov/api/v1/documents.json", {
            "conditions[term]": terms[:500], "per_page": 12, "order": "relevance",
        }, self.user_agent, deadline)
        candidates = []
        for record in payload.get("results", ())[:12]:
            if not isinstance(record, dict):
                continue
            url = normalize_url(record.get("html_url"))
            if not url or not url.startswith("https://www.federalregister.gov/documents/"):
                continue
            pdf = normalize_url(record.get("pdf_url"))
            try:
                published = date.fromisoformat(record["publication_date"])
            except (KeyError, TypeError, ValueError):
                published = None
            agencies = record.get("agencies") or []
            headings = tuple(agency.get("name", "") for agency in agencies[:4] if isinstance(agency, dict))
            headings += (record.get("document_number", ""), record.get("type", ""))
            candidates.append(Candidate(
                url, record.get("title", ""), record.get("abstract") or "",
                headings=headings, published_at=published,
                links=(pdf,) if pdf and pdf.startswith("https://www.govinfo.gov/") else (),
                source_kind="federal_register",
            ))
        return candidates


class PyPIDiscovery:
    def __init__(self, client, user_agent: str):
        self.client = client
        self.user_agent = user_agent

    def __call__(self, query, *, search_url, account, deadline):
        match = PACKAGE.search(query)
        if search_url is not None or account is not None or not match:
            return ()
        name = re.sub(r"[-_.]+", "-", (match[1] or match[2]).lower())
        version_match = RELEASE_VERSION.search(query)
        requested = version_match[1] if version_match else None
        prefix = f"https://pypi.org/pypi/{quote(name, safe='')}"
        endpoint = f"{prefix}/{requested}/json" if requested else f"{prefix}/json"
        payload = public_json(self.client, endpoint, {}, self.user_agent, deadline,
                              max_bytes=1024 * 1024, empty_on_not_found=True)
        info = payload.get("info")
        if not isinstance(info, dict) or not isinstance(info.get("version"), str):
            return ()
        version = info["version"]
        name = info.get("name") or name
        releases_url = f"https://pypi.org/project/{quote(name, safe='')}/{quote(version, safe='')}/"
        publications = []
        for file in payload.get("urls", ()):
            timestamp = file.get("upload_time_iso_8601") if isinstance(file, dict) else None
            if isinstance(timestamp, str):
                try:
                    publications.append(date.fromisoformat(timestamp[:10]))
                except ValueError:
                    continue
        return (Candidate(
            releases_url, f"{name} {version} on PyPI", info.get("summary") or "",
            headings=(name, "Python package release"), versions=(version,),
            published_at=min(publications) if publications else None, source_kind="pypi",
        ),)
