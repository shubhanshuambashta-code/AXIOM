"""Bounded HTTPX fetcher with per-hop URL validation and credential scoping."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
import ipaddress
import re
from time import monotonic
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
import httpx

from axiom.browser.security import (
    URLSecurityError,
    auth_origin_for,
    parse_cookie_header,
    same_origin,
    scoped_headers,
    validate_fetch_url,
)
from axiom.browser.transport import new_fetch_client, stream_checked

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_ALLOWED_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "application/json",
    "application/xml",
    "text/xml",
)


class FetchBlockedError(Exception):
    """Raised when access is denied by policy, origin restrictions, or remote auth."""

    def __init__(self, message: str, *, code: str = "blocked", status: int = 403):
        super().__init__(message)
        self.code = code
        self.status = status


class FetchNotFoundError(Exception):
    """Raised when the remote resource does not exist."""


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    body: str
    session_cookie: str = field(default="", repr=False, kw_only=True)
    pdf_bytes: bytes | None = field(default=None, repr=False, kw_only=True)
    render_mode: str = "http"
    headers: Mapping[str, str] = field(default_factory=dict)
    login_required: bool = False
    warnings: tuple[dict[str, str], ...] = ()


def _is_text_content_type(header_val: str) -> bool:
    if not header_val:
        return True
    lowered = header_val.split(";", 1)[0].strip().lower()
    if lowered.startswith("text/"):
        return True
    return any(lowered == allowed for allowed in _ALLOWED_CONTENT_TYPES)


def _decode_body(raw: bytes, content_type: str) -> str:
    match = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    if match:
        try:
            return raw.decode(match.group(1), errors="replace")
        except LookupError:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _extract_set_cookies(response: httpx.Response) -> dict[str, str]:
    jar: dict[str, str] = {}
    for header_val in response.headers.get_list("set-cookie"):
        sc = SimpleCookie()
        try:
            sc.load(header_val)
        except Exception:
            continue
        for morsel_name, morsel in sc.items():
            jar[morsel_name] = morsel.value
    return jar


def _format_cookies(cookies: Mapping[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k)


def _looks_like_login_page(status_code: int, html_text: str, final_url: str) -> bool:
    if status_code in (401, 403):
        return True
    if not html_text:
        return False
    lowered_url = final_url.lower()
    if any(tok in lowered_url for tok in ("/login", "/signin", "/sign-in", "/auth")):
        if 'type="password"' in html_text.lower() or "type='password'" in html_text.lower():
            return True
    lowered = html_text[:6000].lower()
    if '<input' in lowered and 'type="password"' in lowered and len(lowered) < 4000:
        return True
    return False


class SafeHttpFetcher:
    """Fetches web pages safely with manual redirect validation and strict auth scoping."""

    def __init__(
        self,
        *,
        user_agent: str,
        timeout_seconds: float = 8.0,
        max_bytes: int = 5 * 1024 * 1024,
        max_redirects: int = 5,
        allow_loopback: bool = False,
        skip_dns: bool = False,
        client: httpx.Client | None = None,
    ):
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.allow_loopback = allow_loopback
        # Only injected transports (such as a MockTransport) may bypass DNS.
        self.skip_dns = skip_dns and client is not None
        self._external_client = client

    def _client(self) -> tuple[httpx.Client, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return new_fetch_client(), True

    def _stream(self, client, method, url, *, deadline, headers, form=None):
        return stream_checked(client, method, url, deadline=deadline,
                              timeout_seconds=self.timeout_seconds, headers=headers, form=form,
                              allow_loopback=self.allow_loopback, skip_dns=self.skip_dns)

    def _read_bounded(self, response: httpx.Response, deadline: float) -> tuple[bytes, bool]:
        buf = bytearray()
        truncated = False
        for chunk in response.iter_bytes():
            if monotonic() >= deadline:
                raise TimeoutError("HTTP response body exceeded deadline.")
            if len(buf) + len(chunk) > self.max_bytes:
                remaining = self.max_bytes - len(buf)
                if remaining > 0:
                    buf.extend(chunk[:remaining])
                truncated = True
                break
            buf.extend(chunk)
        return bytes(buf), truncated

    def _attempt_form_login(
        self,
        client: httpx.Client,
        account: Mapping[str, str],
        auth_origin: str,
        deadline: float,
    ) -> dict[str, str]:
        """Perform a bounded same-origin form login if username/password/login_url are provided."""
        login_url_raw = account.get("login_url", "").strip()
        username = account.get("username", "")
        password = account.get("password", "")
        if not (login_url_raw and username and password):
            return {}
        login_url = validate_fetch_url(
            login_url_raw,
            allow_loopback=self.allow_loopback,
            skip_dns=True,
        )
        if not same_origin(login_url, auth_origin):
            return {}
        cookies: dict[str, str] = {}
        try:
            headers = {"User-Agent": self.user_agent}
            with self._stream(client, "GET", login_url, headers=headers, deadline=deadline) as resp:
                cookies.update(_extract_set_cookies(resp))
                raw, _ = self._read_bounded(resp, deadline)
            html_text = _decode_body(raw, resp.headers.get("content-type", ""))
            soup = BeautifulSoup(html_text, "lxml")
            form = None
            for candidate in soup.find_all("form"):
                if candidate.find("input", attrs={"type": re.compile(r"^password$", re.I)}):
                    form = candidate
                    break
            action_url = login_url
            payload: dict[str, str] = {}
            if form is not None:
                action = form.get("action")
                if action:
                    action_url = urljoin(login_url, action)
                for inp in form.find_all("input"):
                    name = inp.get("name")
                    if not name:
                        continue
                    itype = (inp.get("type") or "text").lower()
                    if itype == "password":
                        payload[name] = password
                    elif itype in {"hidden", "submit"}:
                        payload[name] = inp.get("value", "")
                    elif itype in {"email", "text"} and any(
                        k in name.lower() for k in ("user", "email", "login", "name", "acct")
                    ):
                        payload[name] = username
                if not any(v == username for v in payload.values()):
                    payload.setdefault("username", username)
                if not any(v == password for v in payload.values()):
                    payload.setdefault("password", password)
            else:
                payload = {"username": username, "password": password}

            action_url = validate_fetch_url(
                action_url,
                allow_loopback=self.allow_loopback,
                skip_dns=True,
            )
            if not same_origin(action_url, auth_origin):
                return {}
            post_headers = {"User-Agent": self.user_agent}
            if cookies:
                post_headers["Cookie"] = _format_cookies(cookies)
            with self._stream(
                client, "POST", action_url, form=payload, headers=post_headers, deadline=deadline,
            ) as post_resp:
                cookies.update(_extract_set_cookies(post_resp))
        except (httpx.HTTPError, URLSecurityError, TimeoutError):
            return {}
        return cookies

    def fetch(
        self,
        url: str,
        *,
        account: Mapping[str, str] | None = None,
        deadline: float | None = None,
        auth_scope_url: str | None = None,
    ) -> FetchResult:
        end = deadline if deadline is not None else monotonic() + self.timeout_seconds
        try:
            current_url = validate_fetch_url(
                url, allow_loopback=self.allow_loopback, skip_dns=True
            )
            auth_origin = auth_origin_for(account, auth_scope_url or current_url)
            if auth_origin and not same_origin(current_url, auth_origin):
                raise URLSecurityError("Fetch target is outside the authorized origin.")
            if auth_origin and urlsplit(current_url).scheme != "https":
                host = urlsplit(current_url).hostname or ""
                try:
                    loopback = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    loopback = host == "localhost" or host.endswith(".localhost")
                if not (self.allow_loopback and loopback):
                    raise URLSecurityError("Credentialed requests require HTTPS.")
        except URLSecurityError as exc:
            raise FetchBlockedError(str(exc), code="blocked", status=403) from exc

        effective_cookies: dict[str, str] = {}
        if account and account.get("cookie"):
            effective_cookies.update(parse_cookie_header(account["cookie"]))

        client, should_close = self._client()
        tried_form_login = False
        warnings: list[dict[str, str]] = []
        try:
            for hop in range(self.max_redirects + 1):
                remaining = end - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Fetch deadline exceeded.")
                scoped_account = dict(account) if account else None
                if scoped_account is not None and effective_cookies:
                    scoped_account["cookie"] = _format_cookies(effective_cookies)

                headers = scoped_headers(
                    current_url,
                    account=scoped_account,
                    auth_origin=auth_origin,
                    user_agent=self.user_agent,
                )
                with self._stream(
                    client, "GET", current_url, headers=headers, deadline=end
                ) as response:
                    status = response.status_code
                    if same_origin(current_url, auth_origin):
                        effective_cookies.update(_extract_set_cookies(response))

                    if status in _REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchBlockedError("Redirect missing Location header.")
                        if hop >= self.max_redirects:
                            raise FetchBlockedError("Too many redirects.")
                        next_raw = urljoin(current_url, location)
                        try:
                            next_url = validate_fetch_url(
                                next_raw,
                                allow_loopback=self.allow_loopback,
                                skip_dns=True,
                            )
                        except URLSecurityError as exc:
                            raise FetchBlockedError(f"Blocked redirect target: {exc}") from exc
                        # If redirecting away from auth origin, drop credentials on next hop!
                        if auth_origin and not same_origin(next_url, auth_origin):
                            warnings.append({
                                "code": "cross_origin_redirect",
                                "message": "Dropped credentials after cross-origin redirect.",
                            })
                        current_url = next_url
                        continue

                    if status == 404:
                        raise FetchNotFoundError("Remote page returned HTTP 404.")

                    content_type = response.headers.get("content-type", "")
                    is_pdf = content_type.split(";", 1)[0].strip().lower() == "application/pdf"
                    if not is_pdf and not _is_text_content_type(content_type):
                        raise FetchBlockedError(
                            f"Unsupported content type: {content_type.split(';', 1)[0]}",
                            code="unsupported",
                            status=400,
                        )
                    raw, truncated = self._read_bounded(response, end)
                    if truncated:
                        warnings.append({
                            "code": "truncated",
                            "message": "Response body exceeded configured byte budget.",
                        })
                    body = "" if is_pdf else _decode_body(raw, content_type)
                    login_req = _looks_like_login_page(status, body, current_url)

                    # If protected and account has form-login credentials, attempt login once
                    if (
                        login_req
                        and not tried_form_login
                        and account
                        and auth_origin
                        and same_origin(current_url, auth_origin)
                        and account.get("username")
                        and account.get("password")
                        and account.get("login_url")
                    ):
                        tried_form_login = True
                        login_cookies = self._attempt_form_login(client, account, auth_origin, end)
                        if login_cookies:
                            effective_cookies.update(login_cookies)
                            continue

                    if login_req:
                        warnings.append({
                            "code": "login_required",
                            "message": "Authentication appears to be required for this resource.",
                        })
                    kept_headers = {
                        k.lower(): v
                        for k, v in response.headers.items()
                        if k.lower() in {"content-type", "last-modified", "etag", "date", "cache-control"}
                    }
                    return FetchResult(
                        requested_url=url,
                        final_url=current_url,
                        status_code=status,
                        content_type=content_type,
                        body=body,
                        session_cookie=_format_cookies(effective_cookies) if same_origin(current_url, auth_origin) else "",
                        pdf_bytes=raw if is_pdf else None,
                        render_mode="http",
                        headers=kept_headers,
                        login_required=login_req,
                        warnings=tuple(warnings),
                    )
            raise FetchBlockedError("Too many redirects.")
        except URLSecurityError as exc:
            raise FetchBlockedError(str(exc)) from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError("HTTP fetch timed out.") from exc
        except httpx.HTTPError as exc:
            raise OSError("HTTP fetch failed.") from exc
        finally:
            if should_close:
                client.close()
