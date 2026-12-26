"""URL validation, SSRF protection, and credential scoping."""

from collections.abc import Mapping
import hashlib
import ipaddress
import socket
from urllib.parse import urlsplit

from axiom.discovery import normalize_url

_DEFAULT_PORTS = {"http": 80, "https": 443}
_LOCALHOST_NAMES = frozenset({"localhost", "localhost.localdomain"})


class URLSecurityError(ValueError):
    """Raised when a URL or redirect violates fetch safety policy."""


def origin_of(url: str | None) -> tuple[str, str, int] | None:
    normalized = normalize_url(url) if url else None
    if not normalized:
        return None
    parts = urlsplit(normalized)
    host = (parts.hostname or "").lower()
    port = parts.port or _DEFAULT_PORTS.get(parts.scheme, 0)
    return (parts.scheme, host, port)


def same_origin(url_a: str | None, url_b: str | None) -> bool:
    orig_a = origin_of(url_a)
    orig_b = origin_of(url_b)
    return orig_a is not None and orig_a == orig_b


def auth_origin_for(account: Mapping[str, str] | None, fallback_url: str) -> str | None:
    """Determine the single origin authorized to receive request credentials."""
    if not account:
        return None
    login_url = account.get("login_url", "").strip()
    if login_url and normalize_url(login_url):
        return normalize_url(login_url)
    return normalize_url(fallback_url)


def auth_scope_id(account: Mapping[str, str] | None, target_url: str) -> str:
    """Return an opaque hash isolating cached state by authorization context.

    Never embeds raw credentials or cookies in cache keys or logs.
    """
    if not account:
        return "anon"
    origin = auth_origin_for(account, target_url) or ""
    has_creds = any(account.get(k, "") for k in ("username", "password", "cookie", "login_url"))
    if not has_creds:
        return "anon"
    digest = hashlib.sha256()
    digest.update(origin.encode("utf-8"))
    for key in ("username", "password", "login_url", "cookie"):
        digest.update(b"\x00")
        digest.update(key.encode("utf-8"))
        digest.update(b"=")
        digest.update(account.get(key, "").encode("utf-8"))
    return "auth_" + digest.hexdigest()[:24]


def _check_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> None:
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        raise URLSecurityError("Destination address is not permitted.")
    if addr.is_loopback:
        if not allow_loopback:
            raise URLSecurityError("Loopback destinations are blocked by policy.")
        return
    if addr.is_private or addr.is_reserved:
        raise URLSecurityError("Private or reserved destinations are blocked by policy.")


def validate_fetch_url(
    raw_url: str,
    *,
    allow_loopback: bool = False,
    skip_dns: bool = False,
) -> str:
    """Validate and normalize an HTTP(S) fetch target against SSRF rules."""
    url = normalize_url(raw_url)
    if not url:
        raise URLSecurityError("URL must be a valid HTTP or HTTPS address.")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host:
        raise URLSecurityError("URL is missing a hostname.")

    # Literal IP check
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        _check_ip(ip, allow_loopback=allow_loopback)
        return url

    if host in _LOCALHOST_NAMES or host.endswith(".localhost"):
        if not allow_loopback:
            raise URLSecurityError("Loopback destinations are blocked by policy.")
        return url

    if skip_dns:
        return url

    port = parts.port or _DEFAULT_PORTS.get(parts.scheme, 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise URLSecurityError("Hostname could not be resolved.") from exc
    if not infos:
        raise URLSecurityError("Hostname returned no addresses.")
    for info in infos:
        sockaddr = info[4]
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except (ValueError, IndexError):
            raise URLSecurityError("Invalid resolved IP address.") from None
        _check_ip(resolved, allow_loopback=allow_loopback)
    return url


def parse_cookie_header(cookie_str: str) -> dict[str, str]:
    """Parse a raw Cookie header string into name/value pairs safely."""
    cookies: dict[str, str] = {}
    if not cookie_str:
        return cookies
    for segment in cookie_str.split(";"):
        segment = segment.strip()
        if "=" not in segment:
            continue
        name, value = segment.split("=", 1)
        name = name.strip()
        if name and not any(ch in name for ch in "\r\n\t "):
            cookies[name] = value.strip()
    return cookies


def scoped_headers(
    target_url: str,
    *,
    account: Mapping[str, str] | None,
    auth_origin: str | None,
    user_agent: str,
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build request headers, attaching Cookie only for the authorized origin."""
    headers: dict[str, str] = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if extra_headers:
        for key, value in extra_headers.items():
            if key.lower() not in {"cookie", "authorization", "host"}:
                headers[key] = value
    if account and auth_origin and same_origin(target_url, auth_origin):
        raw_cookie = account.get("cookie", "").strip()
        if raw_cookie and "\r" not in raw_cookie and "\n" not in raw_cookie:
            headers["Cookie"] = raw_cookie
    return headers
