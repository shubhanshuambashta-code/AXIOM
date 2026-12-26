from datetime import date
from time import monotonic

from flask import Flask
import httpx
import pytest

from axiom.api.find import create_find_blueprint
from axiom.discovery import Candidate, DiscoveryRouter, normalize_candidates
from axiom.providers import WikipediaDiscovery
from axiom.ranking import rank, tokenize


BASE = {"contract": "agent-search/1", "query": "Aster release 2.4", "role": None, "freshness": None}


def client(provider):
    app = Flask(__name__)
    app.register_blueprint(create_find_blueprint(provider))
    return app.test_client()


def test_version_beats_generic_recency():
    wrong = Candidate("https://example.org/v2.5", "Aster release 2.5", "Aster release notes", published_at=date(2026, 1, 1))
    right = Candidate("https://example.org/v2.4", "Aster release 2.4", published_at=date(2024, 1, 1))
    assert rank("latest Aster release 2.4", [wrong, right], max_age_days=30)[0][0] == right


def test_tokenizer_and_exact():
    assert tokenize("Use requests.get() and ERR_CONNECTION_RESET") == ["use", "requests.get()", "err_connection_reset"]
    target = Candidate("https://example.org/target", "Handle ERR_CONNECTION_RESET")
    spam = Candidate("https://example.org/spam", "Handle connection", "handle connection " * 500)
    assert rank("Handle ERR_CONNECTION_RESET", [spam, target], max_age_days=None)[0][0] == target


def test_historical_cutoff():
    early = Candidate("https://example.org/a", "Aster release archive", published_at=date(2020, 1, 1))
    late = Candidate("https://example.org/b", "Aster release archive", published_at=date(2024, 1, 1))
    assert rank("Aster release before 2024-01-01", [late, early], max_age_days=None)[0][0] == early


def test_normalization():
    items = [None, Candidate("javascript:alert(1)", "invalid"),
             Candidate("https://example.org:443/?version=2#heading", None, published_at="yesterday"),
             Candidate("https://EXAMPLE.org/?version=2", "same URL"),
             Candidate("https://example.org/?version=3", "another version")]
    results = normalize_candidates(items)
    assert [item.url for item in results] == ["https://example.org/?version=2", "https://example.org/?version=3"]
    assert results[0].published_at is None


def test_site_routing_uses_exact_supplied_url_and_account():
    account = {"username": "fixture", "password": "fixture", "login_url": "https://unseen.example.org/login",
               "cookie": "fixture"}
    source = "https://unseen.example.org/search?edition=2#form"

    def site(query, **kwargs):
        assert kwargs["search_url"] == source
        assert kwargs["account"] == account
        assert kwargs["deadline"] > monotonic()
        return [Candidate("https://unseen.example.org/docs?v=2.4", "Aster release 2.4")]

    response = client(DiscoveryRouter(lambda *a, **kw: pytest.fail("public called"), site)).post(
        "/find", json={**BASE, "account": account, "source": {"search_url": source}})
    assert response.status_code == 200
    assert set(response.json) == {"results"}
    assert set(response.json["results"][0]) == {"url", "title", "date", "trust", "why"}
    assert response.json["results"][0]["date"] is None


@pytest.mark.parametrize("changes", [
    {"contract": "wrong"}, {"query": None}, {"role": 4}, {"freshness": {"max_age_days": True}},
    {"source": {"search_url": "file:///tmp/a"}}, {"account": {"cookie": "fixture"}}, {"freshness": []},
])
def test_invalid_requests(changes):
    response = client(lambda *a, **kw: pytest.fail("discovery called")).post("/find", json={**BASE, **changes})
    assert response.status_code == 400
    assert response.json["error"]["code"] == "unsupported"


def test_private_request_never_falls_back_to_public():
    response = client(DiscoveryRouter(lambda *a, **kw: pytest.fail("public called"))).post(
        "/find", json={**BASE, "source": {"search_url": "https://unseen.example.org/search"}})
    assert response.status_code == 403


def test_public_path_never_receives_account():
    def public(query, **kwargs):
        assert kwargs["account"] is None
        return ()
    account = dict.fromkeys(("username", "password", "login_url", "cookie"), "fixture")
    response = client(public).post("/find", json={**BASE, "account": account})
    assert response.json == {"results": []}
    assert response.headers["Cache-Control"] == "no-store"


def test_login_origin_must_match_before_adapter_receives_account():
    response = client(lambda *a, **kw: pytest.fail("discovery called")).post("/find", json={
        **BASE, "source": {"search_url": "https://generated.example/search"},
        "account": {"username": "", "password": "", "cookie": "",
                    "login_url": "https://login.example/login"},
    })
    assert response.status_code == 403
    assert response.json["error"]["code"] == "blocked"
    assert response.headers["Cache-Control"] == "no-store"


def test_authenticated_results_stay_on_the_supplied_search_origin():
    site = "https://generated.example"
    allowed = Candidate(site + ":443/evidence", "Aster release 2.4")
    outside = Candidate("https://outside.example/evidence", "Aster release 2.4")
    response = client(lambda *a, **kw: [outside, allowed]).post("/find", json={
        **BASE, "source": {"search_url": site + "/search"},
        "account": {"username": "", "password": "", "cookie": "", "login_url": site + "/login"},
    })
    assert response.status_code == 200
    assert [item["url"] for item in response.json["results"]] == [site + "/evidence"]


def test_candidate_normalization_discards_invalid_links_without_dropping_document():
    docs = [Candidate("https://example.org/", "Aster", links=None),
            Candidate("https://example.org/release", "Aster release",
                      links=("https://example.org/notes", None))]
    assert [item.links for item in normalize_candidates(docs)] == [(), ("https://example.org/notes",)]


def test_timeout_returns_empty():
    def timeout(*args, **kwargs):
        raise TimeoutError
    assert client(timeout).post("/find", json=BASE).json == {"results": []}


def test_result_count_and_size():
    docs = [Candidate(f"https://example.org/{i}", "Aster " + "𐐷" * 350) for i in range(100)]
    response = client(lambda *a, **kw: docs).post("/find", json=BASE)
    assert len(response.json["results"]) == 10
    assert len(response.data) <= 65536


def test_result_byte_budget_binds_with_long_unicode_metadata():
    docs = [Candidate(f"https://example.org/{i}/" + "a" * 3950, "Aster " + "𐐷" * 294)
            for i in range(20)]
    response = client(lambda *a, **kw: docs).post("/find", json=BASE)
    assert 0 < len(response.json["results"]) < 10
    assert len(response.data) <= 65536


def test_wikipedia_response():
    def handler(request):
        assert request.url.host == "en.wikipedia.org"
        assert request.url.params["srsearch"] == BASE["query"]
        assert request.headers["User-Agent"] == "fixture"
        assert "cookie" not in request.headers
        return httpx.Response(200, json={"query": {"search": [{"title": "Aster",
            "snippet": "<span>Aster</span> release &amp; dates", "timestamp": "2026-12-26T00:00:00Z"}, None]}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        response = client(DiscoveryRouter(WikipediaDiscovery(http, "fixture"))).post("/find", json=BASE)
    assert response.json["results"][0]["date"] is None
