"""Check an authorized test site's evidence through a local integrated server."""

import argparse
import json
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from axiom.discovery import normalize_url


class ProbeError(Exception):
    """A verification error whose message contains no request data."""


def verify(client: httpx.Client, fixture: dict) -> dict:
    find = fixture.get("find")
    target = normalize_url(fixture.get("expected_url"))
    marker = fixture.get("expected_text")
    if not isinstance(find, dict) or not target or not isinstance(marker, str) or not marker:
        raise ProbeError("The sample needs a find request, expected URL and protected evidence marker.")
    source = find.get("source")
    account = find.get("account")
    search = normalize_url(source.get("search_url")) if isinstance(source, dict) else None
    if not search or urlsplit(search)[:2] != urlsplit(target)[:2] or not isinstance(account, dict):
        raise ProbeError("The sample must use an account and an expected URL on the supplied search origin.")
    if find.get("contract") != "agent-search/1" or not isinstance(find.get("query"), str):
        raise ProbeError("The sample must contain the official find request.")
    timings = {}

    def post(step, route, body, *, allow_denied=False):
        started = perf_counter()
        try:
            response = client.post(route, json=body, follow_redirects=False)
        except httpx.HTTPError:
            raise ProbeError(f"{step} could not reach the local engine.") from None
        timings[step] = round((perf_counter() - started) * 1000, 1)
        try:
            data = response.json()
        except ValueError:
            raise ProbeError(f"{step} returned non-JSON data.") from None
        if not isinstance(data, dict):
            raise ProbeError(f"{step} returned an unexpected response.")
        denied = (response.status_code in {401, 403, 404} and isinstance(data.get("error"), dict)
                  and data["error"].get("code") in {"blocked", "not_found"})
        if response.status_code != 200 and not (allow_denied and denied):
            raise ProbeError(f"{step} returned HTTP {response.status_code}.")
        return data

    found = post("find", "/find", find)
    results = found.get("results")
    if not isinstance(results, list) or len(results) > 10:
        raise ProbeError("Find did not return a valid results list.")
    result_rank = next((index for index, item in enumerate(results, 1)
                        if isinstance(item, dict) and normalize_url(item.get("url")) == target), None)
    if result_rank is None:
        raise ProbeError("Find did not return the expected source.")
    common = {"contract": "agent-search/1", "url": fixture["expected_url"]}
    data = post("inspect", "/inspect", {**common, "query": find["query"], "account": account})
    outline = data.get("outline")
    if not isinstance(outline, list) or not outline or len(outline) > 200:
        raise ProbeError("Inspect did not return a valid slice outline.")
    slice_hint = fixture.get("slice_title")
    if slice_hint is not None and (not isinstance(slice_hint, str) or not slice_hint.strip()):
        raise ProbeError("The optional slice title must be a nonempty string.")
    slice_id = next((entry["slice_id"] for entry in outline if isinstance(entry, dict)
                     and isinstance(entry.get("slice_id"), str) and 0 < len(entry["slice_id"]) <= 200
                     and (slice_hint is None or slice_hint == entry.get("title"))), None)
    if slice_id is None:
        raise ProbeError("Inspect did not return the expected slice.")
    opened = {**common, "slice_id": slice_id}
    data = post("authorized_open", "/open", {**opened, "account": account})
    if (data.get("slice_id") != slice_id or not isinstance(data.get("content"), str)
            or marker not in data["content"]):
        raise ProbeError("Authorized open did not return the expected evidence.")
    data = post("unauthenticated_open", "/open", opened, allow_denied=True)
    if isinstance(data.get("content"), str) and marker in data["content"]:
        raise ProbeError("Protected evidence was also returned without the account.")
    warnings = data.get("warnings")
    access_error = data.get("error")
    restricted = isinstance(access_error, dict) and access_error.get("code") in {"blocked", "not_found"}
    if not restricted and not any(
        isinstance(warning, dict) and warning.get("code") in {"login_required", "not_found"}
        for warning in (warnings if isinstance(warnings, list) else [])
    ):
        raise ProbeError("Unauthenticated open did not report an access restriction.")
    return {"find_rank": result_rank, "result_count": len(results), "timings_ms": timings,
            "authenticated_evidence": True, "unauthenticated_evidence_blocked": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path, help="Authorized local JSON sample")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    try:
        fixture = json.loads(args.fixture.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        parser.exit(1, "Could not read the authorized JSON sample.\n")
    if not isinstance(fixture, dict) or not 1 <= args.port <= 65535:
        parser.exit(1, "Invalid sample or local engine port.\n")
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=65) as client:
            print(json.dumps(verify(client, fixture), indent=2))
    except ProbeError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
