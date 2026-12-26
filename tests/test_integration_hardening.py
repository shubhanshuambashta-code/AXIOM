"""Regression checks for the shared application boundaries."""

import socket
from threading import Event
from time import monotonic

import httpx
import pytest

from axiom.adapters import SafeSiteDiscovery
from axiom.browser.adaptive_fetcher import AdaptiveFetcher
from axiom.browser.http_fetcher import FetchResult, SafeHttpFetcher
from axiom.browser.transport import stream_checked
from axiom.config import AxiomConfig
from axiom.server import create_app
from axiom.service import WebPipeline
from axiom.storage.cache import SnapshotCache


def test_checked_request_uses_validated_address_and_original_tls_name(monkeypatch):
    resolved = []

    def resolve(host, port, **kwargs):
        resolved.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handler(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "fixture.example:8443"
        assert request.extensions["sni_hostname"] == "fixture.example"
        assert request.url.raw_path == b"/release?a=1"
        return httpx.Response(200, text="fixture")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with stream_checked(client, "GET", "https://fixture.example:8443/release?a=1",
                            deadline=monotonic() + 5, timeout_seconds=2, allow_loopback=False) as response:
            assert response.read() == b"fixture"
    assert resolved == [("fixture.example", 8443)]


def test_dns_timeout_aborts_before_any_connection(monkeypatch):
    finished = Event()

    def delayed_lookup(*args, **kwargs):
        finished.wait(2)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", delayed_lookup)
    try:
        with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("request opened"))) as client:
            with pytest.raises(TimeoutError):
                with stream_checked(client, "GET", "https://fixture.example/",
                                    deadline=monotonic() + 0.1, timeout_seconds=1, allow_loopback=False):
                    pytest.fail("request opened")
    finally:
        finished.set()


def test_framework_errors_also_use_the_contract():
    app = create_app(AxiomConfig(enable_cache=False, enable_playwright=False))

    def unexpected():
        raise RuntimeError("synthetic diagnostic must stay out of the response")

    app.add_url_rule("/fixture-error", view_func=unexpected)
    try:
        client = app.test_client()
        for route, status, code in (("/missing", 404, "not_found"), ("/open", 405, "unsupported"),
                                    ("/fixture-error", 500, "internal")):
            result = client.get(route)
            assert result.status_code == status and result.json["error"]["code"] == code
            assert set(result.json["error"]) == {"code", "message"}
            assert result.headers["Cache-Control"] == "no-store"
    finally:
        app.extensions["axiom_cleanup"]()

def test_preexisting_http_client_cookies_are_not_inherited():
    def seen(request):
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers
        return httpx.Response(200, text="fixture")

    with httpx.Client(transport=httpx.MockTransport(seen), cookies={"fixture": "preexisting"},
                      auth=("fixture-user", "fixture-value")) as client:
        fetcher = SafeHttpFetcher(user_agent="AXIOM", skip_dns=True, client=client)
        assert fetcher.fetch("https://fixture.example/public").status_code == 200


@pytest.mark.parametrize("route", ["/inspect", "/open"])
def test_evidence_api_rejects_foreign_login_origin_before_fetch(route):
    app = create_app(AxiomConfig(enable_playwright=False, enable_cache=False))
    try:
        response = app.test_client().post(route, json={
            "contract": "agent-search/1", "url": "https://source.example/docs",
            "query": "guide", "slice_id": "example",
            "account": {"username": "", "password": "", "cookie": "",
                        "login_url": "https://other.example/login"},
        })
        assert response.status_code == 403
        assert response.json == {"error": {"code": "blocked",
                                          "message": "Login URL is outside the requested source origin."}}
        assert response.headers["Cache-Control"] == "no-store"
    finally:
        app.extensions["axiom_cleanup"]()


def test_generated_style_search_preserves_repeated_filters():
    site = "https://fixture.example"

    def handler(request):
        assert request.url.params.get_list("facet") == ["manuals", "releases"]
        if "term" not in request.url.params:
            return httpx.Response(200, html='<form><input name="term" type="search"></form>')
        assert request.url.params["term"] == "Aster release"
        return httpx.Response(200, html='<article><a href="/release">Aster release</a></article>')

    config = AxiomConfig(enable_cache=False, enable_playwright=False)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        web = WebPipeline(config, fetcher=AdaptiveFetcher(
            SafeHttpFetcher(user_agent="AXIOM", client=http, skip_dns=True), enable_playwright=False,
        ))
        try:
            found = SafeSiteDiscovery(web)("Aster release",
                search_url=site + "/search?facet=manuals&facet=releases", account=None, deadline=monotonic() + 2)
            assert [source.url for source in found] == [site + "/release"]
        finally:
            web.close()

@pytest.mark.parametrize("route", ["/inspect", "/open"])
def test_timeout_stays_within_published_error_schema(route):
    class SlowSource:
        def get_snapshot(self, *args, **kwargs):
            raise TimeoutError

    app = create_app(AxiomConfig(enable_playwright=False, enable_cache=False), pipeline=SlowSource())
    try:
        response = app.test_client().post(route, json={
            "contract": "agent-search/1", "url": "https://source.example/docs",
            "query": "guide", "slice_id": "example",
        })
        assert response.status_code == 504
        assert response.json["error"]["code"] == "internal"
        assert response.headers["Cache-Control"] == "no-store"
    finally:
        app.extensions["axiom_cleanup"]()


def test_schema_and_snapshot_storage_use_safe_defaults(tmp_path):
    secret_path = tmp_path / "unused.sqlite"
    config = AxiomConfig(cache_path=str(secret_path), max_open_bytes=600,
                         enable_token_budget=False, enable_evidence_scalpel=False)

    class Source:
        def fetch(self, url, **kwargs):
            text = "𐐷" * 200
            return FetchResult(url, url, 200, "text/html", f"<main><h2>Guide</h2><p>{text}</p></main>",
                               warnings=({"code": "js_rendered", "message": "upstream fixture detail"},))

        def close(self):
            pass

    web = WebPipeline(config, fetcher=Source())
    app = create_app(config, pipeline=web)
    client = app.test_client()
    request = {"contract": "agent-search/1", "url": "https://source.example/docs"}
    try:
        assert client.post("/inspect", json=request).status_code == 400
        response = client.post("/inspect", json={**request, "query": "Guide"})
        assert response.status_code == 200
        assert response.json["warnings"] == [{"code": "other", "detail": "The source was rendered in a browser."}]
        opened = client.post("/open", json={**request, "slice_id": response.json["outline"][0]["slice_id"]})
        assert opened.status_code == 200 and len(opened.data) <= 600
        assert any(item["code"] == "partial" for item in opened.json["warnings"])
        assert all(set(item) == {"code", "detail"} for item in opened.json["warnings"])
        assert all("fixture detail" not in item["detail"] for item in opened.json["warnings"])
        assert web.cache.path == ":memory:"
        assert not secret_path.exists()
    finally:
        web.close()
        app.extensions["axiom_cleanup"]()


def test_account_requests_without_a_session_never_reach_the_browser():
    class StaticHttp:
        def fetch(self, url, **kwargs):
            return FetchResult(url, url, 200, "text/html", '<div id="root"></div><script src="app.js"></script>')

    class UnexpectedBrowser:
        def render(self, *args, **kwargs):
            pytest.fail("Credentialed rendering requires a scoped HTTP session")

    fetcher = AdaptiveFetcher(StaticHttp(), UnexpectedBrowser())
    page = fetcher.fetch("https://fixture.example/", account={"cookie": "fixture"})
    assert page.render_mode == "http"
    assert any(warning["code"] == "js_render_unavailable" for warning in page.warnings)


def test_memory_cache_evicts_oldest_snapshot_at_limit():
    cache = SnapshotCache(max_snapshots=1)
    try:
        for page in ("first", "second"):
            url = f"https://source.example/{page}"
            cache.put(url=url, final_url=url, auth_scope="anon", run_id="fixture",
                      render_mode="http", status_code=200, raw_html=page,
                      published_date=None, document_json={}, warnings=[])
        assert cache.get("https://source.example/first", auth_scope="anon", run_id="fixture") is None
        assert cache.get("https://source.example/second", auth_scope="anon", run_id="fixture") is not None
    finally:
        cache.close()
