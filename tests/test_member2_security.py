"""Tests for URL validation, SSRF protection, redirects, and credential scoping."""

import httpx
import pytest

from axiom.browser.http_fetcher import FetchBlockedError, SafeHttpFetcher
from axiom.browser.security import (
    URLSecurityError,
    auth_scope_id,
    same_origin,
    scoped_headers,
    validate_fetch_url,
)


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:pass@example.com/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.10/admin",
        "http://127.0.0.1:8080/local",
        "http://localhost/local",
        "http://0.0.0.0/",
    ],
)
def test_validate_fetch_url_blocks_unsafe_targets(bad_url):
    with pytest.raises(URLSecurityError):
        validate_fetch_url(bad_url, allow_loopback=False, skip_dns=True)


def test_validate_fetch_url_allows_loopback_when_enabled():
    assert validate_fetch_url("http://127.0.0.1:9999/test", allow_loopback=True, skip_dns=True) == "http://127.0.0.1:9999/test"
    assert validate_fetch_url("http://localhost:9999/test", allow_loopback=True, skip_dns=True) == "http://localhost:9999/test"


def test_same_origin_handles_default_ports():
    assert same_origin("https://example.org/a", "https://EXAMPLE.ORG:443/b")
    assert not same_origin("https://example.org/a", "http://example.org/a")
    assert not same_origin("https://example.org/a", "https://other.example.org/a")


def test_auth_scope_id_is_opaque_and_isolated():
    acct_a = {"username": "alice", "password": "secret-password-a", "login_url": "https://a.example/login", "cookie": "sid=aaa"}
    acct_b = {"username": "bob", "password": "secret-password-b", "login_url": "https://a.example/login", "cookie": "sid=bbb"}
    scope_anon = auth_scope_id(None, "https://a.example/doc")
    scope_a = auth_scope_id(acct_a, "https://a.example/doc")
    scope_b = auth_scope_id(acct_b, "https://a.example/doc")
    assert scope_anon == "anon"
    assert scope_a != scope_b
    assert "secret-password" not in scope_a
    assert "sid=aaa" not in scope_a


def test_scoped_headers_drops_cookie_cross_origin():
    acct = {"username": "u", "password": "p", "login_url": "https://site.example/login", "cookie": "session=xyz"}
    same = scoped_headers("https://site.example/private", account=acct, auth_origin="https://site.example/login", user_agent="AXIOM")
    foreign = scoped_headers("https://other.example/public", account=acct, auth_origin="https://site.example/login", user_agent="AXIOM")
    assert same["Cookie"] == "session=xyz"
    assert "Cookie" not in foreign


def test_http_fetcher_drops_cookie_on_cross_origin_redirect():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("cookie")))
        if request.url.host == "origin.example":
            return httpx.Response(302, headers={"Location": "https://external.example/page"})
        return httpx.Response(200, text="<html><body><p>External content</p></body></html>", headers={"content-type": "text/html"})

    acct = {"username": "", "password": "", "login_url": "https://origin.example/login", "cookie": "tok=secret"}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetcher = SafeHttpFetcher(user_agent="AXIOM", skip_dns=True, client=client)
        result = fetcher.fetch("https://origin.example/start", account=acct)

    assert seen == [
        ("https://origin.example/start", "tok=secret"),
        ("https://external.example/page", None),
    ]
    assert result.final_url == "https://external.example/page"
    assert any(w["code"] == "cross_origin_redirect" for w in result.warnings)


def test_http_fetcher_blocks_redirect_to_metadata_ip():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetcher = SafeHttpFetcher(user_agent="AXIOM", skip_dns=True, client=client)
        with pytest.raises(FetchBlockedError):
            fetcher.fetch("https://safe.example/redirect")


def test_http_fetcher_form_login_same_origin():
    authed = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal authed
        if request.url.path == "/secret":
            if request.headers.get("cookie") == "sess=ok":
                return httpx.Response(200, text="<html><body><main><h1>Secret</h1><p>Protected value 42.</p></main></body></html>", headers={"content-type": "text/html"})
            return httpx.Response(401, text="<html><body><p>Login required</p></body></html>", headers={"content-type": "text/html"})
        if request.url.path == "/login" and request.method == "GET":
            return httpx.Response(200, text='<form action="/login" method="post"><input name="username" type="text"><input name="password" type="password"></form>', headers={"content-type": "text/html"})
        if request.url.path == "/login" and request.method == "POST":
            authed = True
            return httpx.Response(302, headers={"Set-Cookie": "sess=ok; Path=/", "Location": "/secret"})
        return httpx.Response(404)

    acct = {"username": "alice", "password": "pw", "login_url": "https://auth.example/login", "cookie": ""}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetcher = SafeHttpFetcher(user_agent="AXIOM", skip_dns=True, client=client)
        res = fetcher.fetch("https://auth.example/secret", account=acct)

    assert authed is True
    assert res.status_code == 200
    assert not res.login_required
    assert "Protected value 42." in res.body
