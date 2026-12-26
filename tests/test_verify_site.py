import json

import httpx
import pytest

from axiom.verify_site import ProbeError, verify


@pytest.mark.parametrize("leaks", [False, True])
def test_probe_checks_credential_scope_without_logging_payload(leaks):
    site = "https://generated.example"
    credentials = {"username": "fixture", "password": "fixture-password", "cookie": "fixture",
                   "login_url": site + "/login"}
    fixture = {
        "find": {"contract": "agent-search/1", "source": {"search_url": site + "/search"},
                 "query": "fixture", "freshness": None, "role": None, "account": credentials},
        "expected_url": site + "/protected",
        "expected_text": "protected evidence marker",
        "slice_title": "Evidence",
    }

    calls = []

    def handler(request):
        assert request.url.host == "127.0.0.1"
        body = json.loads(request.content)
        calls.append((request.url.path, "account" in body))
        if request.url.path == "/find":
            assert body == fixture["find"]
            return httpx.Response(200, json={"results": [{"url": fixture["expected_url"]}]})
        if request.url.path == "/inspect":
            assert body["account"] == credentials
            return httpx.Response(200, json={"outline": [{"title": "Evidence", "slice_id": "one"}]})
        assert body["slice_id"] == "one"
        if "account" in body or leaks:
            return httpx.Response(200, json={"slice_id": "one", "content": fixture["expected_text"]})
        return httpx.Response(403, json={"error": {"code": "blocked", "message": "scope"}})

    with httpx.Client(base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(handler)) as client:
        if leaks:
            with pytest.raises(ProbeError, match="without the account"):
                verify(client, fixture)
        else:
            result = verify(client, fixture)
            assert result["find_rank"] == 1 and result["unauthenticated_evidence_blocked"]
            assert fixture["expected_text"] not in json.dumps(result)
    assert calls == [("/find", True), ("/inspect", True), ("/open", True), ("/open", False)]
