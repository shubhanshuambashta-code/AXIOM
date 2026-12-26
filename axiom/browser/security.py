"""URL validation, SSRF protection, and credential scoping."""

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
import hmac
import ipaddress
import json
import secrets
import socket
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import urlsplit

from axiom.discovery import normalize_url

_DEFAULT_PORTS = {"http": 80, "https": 443}
_LOCALHOST_NAMES = frozenset({"localhost", "localhost.localdomain"})
_SCOPE_KEY = secrets.token_bytes(32)
_DNS_WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="axiom-dns")
_DNS_SLOTS = BoundedSemaphore(4)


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
    target = normalize_url(fallback_url)
    login_url = account.get("login_url", "").strip()
    if not target or (login_url and not same_origin(login_url, target)):
        raise URLSecurityError("Login URL is outside the authorized origin.")
    return target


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
    identity = [origin_of(origin), *(account.get(k, "") for k in
                ("username", "password", "login_url", "cookie"))]
    opaque = hmac.digest(_SCOPE_KEY, json.dumps(identity).encode("ascii"), "sha256")
    return "auth_" + opaque.hex()


def _check_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> None:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        raise URLSecurityError("Destination address is not permitted.")
    if addr.is_loopback:
        if not allow_loopback:
            raise URLSecurityError("Loopback destinations are blocked by policy.")
        return
    if not addr.is_global or addr.is_reserved:
        raise URLSecurityError("Private or reserved destinations are blocked by policy.")


def validate_fetch_url(
    raw_url: str,
    *,
    allow_loopback: bool = False,
    skip_dns: bool = False,
) -> str:
    """Validate and normalize an HTTP(S) fetch target against SSRF rules."""
    return resolve_fetch_target(raw_url, allow_loopback=allow_loopback, skip_dns=skip_dns)[0]


def _lookup(host: str, port: int, deadline: float | None):
    if deadline is None:
        return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    remaining = deadline - monotonic()
    if remaining <= 0 or not _DNS_SLOTS.acquire(timeout=remaining):
        raise TimeoutError("DNS resolution budget exhausted.")
    try:
        pending = _DNS_WORKERS.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except RuntimeError:
        _DNS_SLOTS.release()
        raise
    # A timed-out caller must not let a stuck OS lookup free its worker slot.
    pending.add_done_callback(lambda _: _DNS_SLOTS.release())
    return pending.result(timeout=max(0, deadline - monotonic()))


def resolve_fetch_target(
    raw_url: str, *, allow_loopback: bool = False, skip_dns: bool = False,
    deadline: float | None = None,
) -> tuple[str, str | None]:
    """Return the normalized origin URL and a checked numeric connection target."""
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
        return url, ip.compressed

    if host in _LOCALHOST_NAMES or host.endswith(".localhost"):
        if not allow_loopback:
            raise URLSecurityError("Loopback destinations are blocked by policy.")
        return url, "127.0.0.1"

    if skip_dns:
        return url, None

    port = parts.port or _DEFAULT_PORTS.get(parts.scheme, 80)
    try:
        infos = _lookup(host, port, deadline)
    except socket.gaierror as exc:
        raise URLSecurityError("Hostname could not be resolved.") from exc
    if not infos:
        raise URLSecurityError("Hostname returned no addresses.")
    addresses = []
    for info in infos:
        sockaddr = info[4]
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except (ValueError, IndexError):
            raise URLSecurityError("Invalid resolved IP address.") from None
        _check_ip(resolved, allow_loopback=allow_loopback)
        addresses.append(resolved)
    # Prefer IPv4 where available. Some Windows environments resolve IPv6 but
    # lack an IPv6 route. Every address in the DNS response must pass policy.
    address = min(addresses, key=lambda item: item.version)
    return url, address.compressed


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
