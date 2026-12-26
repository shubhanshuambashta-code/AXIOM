"""End-to-end integration tests for the combined /find, /inspect, and /open server."""

import httpx
import pytest

from axiom.adapters import SafeFollowLink
from axiom.browser.adaptive_fetcher import AdaptiveFetcher, needs_js_rendering
from axiom.browser.http_fetcher import FetchResult, SafeHttpFetcher
from axiom.config import AxiomConfig
from axiom.discovery import DiscoveryBlocked
from axiom.server import create_app
from axiom.service import WebPipeline
from axiom.storage.cache import SnapshotCache
from axiom.verify_site import verify


def _make_config(**overrides) -> AxiomConfig:
    defaults = dict(
        allow_loopback=False,
        skip_dns_check=True,
        enable_playwright=False,
        enable_cache=True,
        cache_path=":memory:",
        enable_injection_guard=True,
        enable_token_budget=True,
        enable_evidence_scalpel=True,
        enable_provenance=False,
        enable_site_discovery=True,
        enable_multihop=True,
    )
    defaults.update(overrides)
    return AxiomConfig(**defaults)


def test_js_shell_detection_heuristics():
    spa = FetchResult(
        requested_url="https://spa.example/",
        final_url="https://spa.example/",
        status_code=200,
        content_type="text/html",
        body='<html><body><div id="root"></div><script src="/app.js"></script></body></html>',
    )
    should, reason = needs_js_rendering(spa)
    assert should is True
    assert "root" in reason

    loading = FetchResult(
        requested_url="https://spa.example/data",
        final_url="https://spa.example/data",
        status_code=200,
        content_type="text/html",
        body='<html><body><p>Loading data, please wait...</p><script src="/app.js"></script></body></html>',
    )
    assert needs_js_rendering(loading)[0] is True

    empty_table = FetchResult(
        requested_url="https://spa.example/table",
        final_url="https://spa.example/table",
        status_code=200,
        content_type="text/html",
        body='<html><body><h1>Schedule</h1><table><thead><tr><th>Time</th><th>Route</th></tr></thead><tbody></tbody></table><p>Dynamic schedule table hydrated after load with live departure information.</p><script src="/tbl.js"></script></body></html>',
    )
    assert needs_js_rendering(empty_table)[0] is True

    static = FetchResult(
        requested_url="https://docs.example/",
        final_url="https://docs.example/",
        status_code=200,
        content_type="text/html",
        body="<html><body><h1>Docs</h1><p>" + ("Rich static content paragraph. " * 20) + "</p></body></html>",
    )
    assert needs_js_rendering(static)[0] is False


def test_integrated_server_passes_verify_site_probe():
    site = "https://generated.example"
    creds = {
        "username": "member",
        "password": "secret",
        "login_url": site + "/login",
        "cookie": "session=valid-token",
    }

    def remote_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(
                200,
                text='<form action="/search"><input name="q" type="search"></form>'
                f'<article><a href="{site}/protected">Quarterly Briefing</a><p>Briefing summary</p></article>',
                headers={"content-type": "text/html"},
            )
        if request.url.path == "/protected":
            if request.headers.get("cookie") == "session=valid-token":
                return httpx.Response(
                    200,
                    text="""
                    <html>
                      <head><title>Quarterly Briefing</title><meta name="pubdate" content="2026-02-01"></head>
                      <body>
                        <main>
                          <h2>Evidence</h2>
                          <p>Authorized revenue figure is 9.4 million USD.</p>
                        </main>
                      </body>
                    </html>
                    """,
                    headers={"content-type": "text/html"},
                )
            return httpx.Response(
                401,
                text="<html><body><p>Please sign in</p></body></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404)

    cfg = _make_config()
    with httpx.Client(transport=httpx.MockTransport(remote_handler)) as remote_http:
        fetcher = AdaptiveFetcher(
            SafeHttpFetcher(user_agent=cfg.user_agent, skip_dns=True, client=remote_http),
            enable_playwright=False,
        )
        pipeline = WebPipeline(cfg, fetcher=fetcher, cache=SnapshotCache(":memory:"))
        app = create_app(cfg, pipeline=pipeline, public_client=remote_http)

        test_client = app.test_client()

        def engine_handler(request: httpx.Request) -> httpx.Response:
            resp = test_client.post(
                request.url.path,
                data=request.content,
                headers={"Content-Type": "application/json"},
            )
            return httpx.Response(resp.status_code, content=resp.data, headers={"content-type": "application/json"})

        fixture = {
            "find": {
                "contract": "agent-search/1",
                "source": {"search_url": site + "/search"},
                "query": "Quarterly Briefing",
                "freshness": None,
                "role": None,
                "account": creds,
            },
            "expected_url": site + "/protected",
            "expected_text": "9.4 million USD",
            "slice_title": "Evidence",
        }
        with httpx.Client(base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(engine_handler)) as probe_client:
            outcome = verify(probe_client, fixture)

        assert outcome["find_rank"] == 1
        assert outcome["authenticated_evidence"] is True
        assert outcome["unauthenticated_evidence_blocked"] is True
        pipeline.close()


def test_inspect_open_validation_and_provenance_flag():
    def remote_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html><head><title>Release</title></head><body><main><h2>Notes</h2><p>Added WAL mode.</p></main></body></html>",
            headers={"content-type": "text/html"},
        )

    cfg = _make_config(enable_provenance=True)
    with httpx.Client(transport=httpx.MockTransport(remote_handler)) as remote_http:
        fetcher = AdaptiveFetcher(
            SafeHttpFetcher(user_agent=cfg.user_agent, skip_dns=True, client=remote_http),
            enable_playwright=False,
        )
        pipeline = WebPipeline(cfg, fetcher=fetcher, cache=SnapshotCache(":memory:"))
        app = create_app(cfg, pipeline=pipeline, public_client=remote_http)
        c = app.test_client()

        assert c.get("/health").json["status"] == "ok"
        assert c.post("/inspect", json={"contract": "wrong", "url": "https://a.example"}).status_code == 400
        assert c.post("/inspect", json={"contract": "agent-search/1", "url": "file:///etc/passwd"}).status_code == 400

        insp = c.post("/inspect", json={"contract": "agent-search/1", "url": "https://docs.example/notes",
                                        "query": "Notes"})
        assert insp.status_code == 200
        assert len(insp.data) <= 65536
        sid = insp.json["outline"][0]["slice_id"]

        missing = c.post("/open", json={"contract": "agent-search/1", "url": "https://docs.example/notes", "slice_id": "nope"})
        assert missing.status_code == 404
        assert missing.json["error"]["code"] == "not_found"

        opened = c.post("/open", json={"contract": "agent-search/1", "url": "https://docs.example/notes", "slice_id": sid})
        assert opened.status_code == 200
        assert len(opened.data) <= 262144
        assert "Added WAL mode." in opened.json["content"]
        assert opened.json["provenance"]["slice_id"] == sid
        assert opened.json["provenance"]["injection_status"] == "clean"
        pipeline.close()


def test_follow_link_blocks_cross_origin_with_account():
    cfg = _make_config()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="ok"))) as remote_http:
        fetcher = AdaptiveFetcher(
            SafeHttpFetcher(user_agent=cfg.user_agent, skip_dns=True, client=remote_http),
            enable_playwright=False,
        )
        pipeline = WebPipeline(cfg, fetcher=fetcher, cache=SnapshotCache(":memory:"))
        follower = SafeFollowLink(pipeline)
        acct = {"username": "a", "password": "b", "login_url": "https://a.example/login", "cookie": "c=1"}
        with pytest.raises(DiscoveryBlocked):
            follower(
                "https://foreign.example/doc",
                search_url="https://a.example/search",
                account=acct,
                deadline=9999999999.0,
            )
        pipeline.close()
