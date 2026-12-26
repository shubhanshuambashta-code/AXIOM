"""Regression checks for the shared application boundaries."""

import socket
from time import monotonic

import httpx
import pytest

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


def test_account_requests_never_reach_the_browser():
    class StaticHttp:
        def fetch(self, url, **kwargs):
            return FetchResult(url, url, 200, "text/html", '<div id="root"></div><script src="app.js"></script>')

    class UnexpectedBrowser:
        def render(self, *args, **kwargs):
            pytest.fail("Authenticated content must stay in HTTP fetching")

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
