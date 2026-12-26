from datetime import date
from time import monotonic

from flask import Flask
import httpx
import numpy as np

from axiom.api.find import create_find_blueprint
from axiom.discovery import Candidate, DiscoveryBlocked, DiscoveryRouter
from axiom.multihop import expand
from axiom.providers import PublicDiscovery, RepositoryDiscovery, ScholarlyDiscovery
from axiom.ranking import rank
from axiom.semantic import SemanticRanker, hybrid_order, reciprocal_rank_fusion


def test_public_providers_and_outage_isolation():
    def handler(request):
        assert "Cookie" not in request.headers
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message": {"items": [
                {"DOI": "10.1234/paper", "title": ["Archive paper"],
                 "published": {"date-parts": [[2020, 4]]}},
            ]}})
        assert request.url.params["q"] == "aster in:name,description fork:false"
        return httpx.Response(200, json={"items": [
            {"html_url": "https://github.com/example/aster", "full_name": "example/aster",
             "stargazers_count": 25},
            {"html_url": "https://github.com/example/fork", "full_name": "example/fork", "fork": True},
        ]})

    def unavailable(*args, **kwargs):
        raise TimeoutError

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        dispatcher = PublicDiscovery(unavailable, ScholarlyDiscovery(http, "test"),
                                     RepositoryDiscovery(http, "test"))
        args = dict(search_url=None, account=None, deadline=monotonic() + 3)
        scholarly = dispatcher("Archive paper", **args)
        assert scholarly[0].url == "https://doi.org/10.1234/paper"
        assert scholarly[0].published_at is None
        repositories = dispatcher("Aster GitHub repository", **args)
        assert len(repositories) == 1 and repositories[0].popularity == 25


class FixtureEncoder:
    def __init__(self):
        self.calls = []

    def encode(self, batch):
        self.calls.append(batch)
        return np.array([[1, 0] if "cancel" in text or "Stop" in text else [0, 1] for text in batch])


def test_semantic_cache_and_relevance():
    encoder = FixtureEncoder()
    vector = SemanticRanker(encoder)
    docs = [Candidate("https://example.org/a", "Remove profile"),
            Candidate("https://example.org/b", "cancel subscription")]
    deadline = monotonic() + 3
    order = vector.search("Stop payment", docs, deadline=deadline)
    assert order == [docs[1].url, docs[0].url]
    assert vector.search("Stop payment", docs, deadline=deadline) == order
    assert [len(batch) for batch in encoder.calls] == [3, 1]
    vector.search("Stop payment", docs, deadline=deadline, private=True)
    assert len(encoder.calls[-1]) == 3
    revised = [Candidate(docs[0].url, "Remove identity"), docs[1]]
    vector.search("Stop payment", revised, deadline=deadline)
    assert len(encoder.calls[-1]) == 2


def test_rrf_and_adaptive_head():
    assert reciprocal_rank_fusion([["a", "b", "b"], ["b", "c"]]) == ["b", "a", "c"]
    docs = {"a": Candidate("a", "Payment invoices"), "b": Candidate("b", "Cancel recurring billing")}
    assert hybrid_order("Stop paying every month", ["a"], ["b", "a"], docs)[0] == "b"


def test_hybrid_failure_leaves_find_functional():
    class BrokenEncoder:
        def encode(self, batch):
            raise RuntimeError

    app = Flask(__name__)
    app.register_blueprint(create_find_blueprint(
        lambda *args, **kwargs: [Candidate("https://example.org", "Aster billing")],
        semantic=SemanticRanker(BrokenEncoder()),
    ))
    response = app.test_client().post("/find", json={
        "contract": "agent-search/1", "query": "Aster billing", "role": None, "freshness": None,
    })
    assert response.status_code == 200
    assert response.json["results"][0]["url"] == "https://example.org/"


def test_named_cutoff_stability_and_comparison():
    previews = Candidate("https://example.org/preview", "Aster 2.1 stable release preview",
                         published_at=date(2024, 3, 1))
    stable = Candidate("https://example.org/stable", "Aster 2.1 stable release",
                       published_at=date(2024, 1, 15))
    old = Candidate("https://example.org/old", "Aster 2.0 release",
                    published_at=date(2023, 1, 1))
    ranked = rank("Aster stable release 2.1 and 2.0 as of February 1, 2024",
                  [previews, stable, old], max_age_days=None)
    assert [doc for doc, _ in ranked][:2] == [stable, old]


def test_multihop_uses_access_scope_and_bounds():
    base = "https://fixture.example/"
    seed = Candidate(base, "Aster release", links=(base + "next", base + "denied"))
    calls = []
    account = {"cookie": "fixture"}

    def fetch(url, **kwargs):
        assert kwargs["account"] is account
        assert kwargs["search_url"] == base
        calls.append(url)
        if url.endswith("denied"):
            raise DiscoveryBlocked
        return Candidate(url, "Aster release", links=(base, base + "next", base + "deep"))

    found = expand("compare Aster release", [seed], fetch, search_url=base, account=account,
                   deadline=monotonic() + 2, max_depth=2, max_requests=3)
    assert [item.url for item in found] == [base + "next", base + "deep"]
    assert calls == [base + "next", base + "denied", base + "deep"]


def test_member2_hooks_work_through_flask():
    site = "https://fixture.example/search"
    href = "https://fixture.example/releases"

    def discover(query, *, search_url, account, deadline):
        assert search_url == site
        return [Candidate("https://fixture.example/docs", "Aster documentation", links=(href,))]

    def follow(url, *, search_url, account, deadline):
        assert url == href and search_url == site and deadline > monotonic()
        return Candidate(url, "Aster release 2.2", "Aster release")

    app = Flask(__name__)
    app.register_blueprint(create_find_blueprint(
        DiscoveryRouter(lambda *a, **kw: (), discover), follow_link=follow,
    ))
    response = app.test_client().post("/find", json={
        "contract": "agent-search/1", "query": "Compare Aster release 2.2", "role": None,
        "freshness": None, "source": {"search_url": site},
    })
    assert response.status_code == 200
    assert response.json["results"][0]["url"] == href
