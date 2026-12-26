"""Thread-safe Playwright worker with reusable browser and isolated auth contexts."""

from collections.abc import Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import queue
import threading
from time import monotonic
import httpx

from axiom.browser.http_fetcher import FetchBlockedError, FetchResult
from axiom.browser.security import (
    URLSecurityError,
    same_origin,
    scoped_headers,
    validate_fetch_url,
)
from axiom.browser.transport import new_fetch_client, stream_checked
from axiom.extraction.pdf_ocr import transcribe_image

_BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font", "websocket"})
_RELAY_HEADERS = frozenset({
    "content-type", "content-security-policy", "cross-origin-resource-policy",
    "access-control-allow-origin", "access-control-expose-headers", "x-content-type-options",
})


class PlaywrightUnavailableError(RuntimeError):
    """Raised when Playwright or Chromium is not installed in the environment."""


@dataclass
class _RenderJob:
    url: str
    account: Mapping[str, str] | None
    auth_scope_url: str | None
    deadline: float
    future: Future


class PlaywrightFetcher:
    """Runs Playwright synchronously on a single dedicated worker thread.

    Flask serves requests across threads by default, and Playwright's sync API is
    not thread-safe. Serializing renders on one worker thread with a reusable
    browser and per-request isolated contexts eliminates crashes while keeping
    latency bounded.
    """

    def __init__(
        self,
        *,
        user_agent: str,
        timeout_seconds: float = 10.0,
        max_bytes: int = 5 * 1024 * 1024,
        allow_loopback: bool = False,
        enable_chart_ocr: bool = False,
    ):
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.allow_loopback = allow_loopback
        self.enable_chart_ocr = enable_chart_ocr
        self._jobs: queue.Queue[_RenderJob | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._available: bool | None = None

    def is_available(self) -> bool:
        if self._available is not None:
            return self._available
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError:
            self._available = False
            return False
        self._available = True
        return True

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if not self.is_available():
                raise PlaywrightUnavailableError("Playwright is not installed.")
            self._thread = threading.Thread(target=self._worker_loop, name="axiom-playwright", daemon=True)
            self._thread.start()

    def _worker_loop(self) -> None:
        from playwright.sync_api import sync_playwright

        pw = None
        browser = None
        try:
            pw = sync_playwright().start()
            launch_args = [
                "--disable-dev-shm-usage", "--disable-quic", "--disable-background-networking",
                "--dns-prefetch-disable", "--host-resolver-rules=MAP * ~NOTFOUND",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ]
            last_exc = None
            for channel in (None, "chrome", "msedge"):
                try:
                    # Native browser connections have no usable proxy or DNS.
                    # Only the checked Python transport below can fetch pages.
                    kwargs = {
                        "headless": True, "args": launch_args, "chromium_sandbox": True,
                        "proxy": {"server": "http://axiom-blocked.invalid:9", "bypass": "<-loopback>"},
                    }
                    if channel is not None:
                        kwargs["channel"] = channel
                    browser = pw.chromium.launch(**kwargs)
                    break
                except Exception as exc:
                    last_exc = exc
            if browser is None:
                raise last_exc or RuntimeError("No Chromium browser available.")
            while True:
                job = self._jobs.get()
                if job is None:
                    break
                if job.future.cancelled() or monotonic() >= job.deadline:
                    if not job.future.done():
                        job.future.set_exception(TimeoutError("Playwright render deadline exceeded."))
                    continue
                try:
                    result = self._execute_render(browser, job)
                except Exception as exc:
                    if not job.future.done():
                        job.future.set_exception(exc)
                else:
                    if not job.future.done():
                        job.future.set_result(result)
        except Exception as startup_exc:
            self._available = False
            while True:
                try:
                    pending = self._jobs.get_nowait()
                except queue.Empty:
                    break
                if pending is not None and not pending.future.done():
                    pending.future.set_exception(
                        PlaywrightUnavailableError(f"Chromium startup failed: {startup_exc}")
                    )
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            if pw is not None:
                try:
                    pw.stop()
                except Exception:
                    pass

    def _execute_render(self, browser, job: _RenderJob) -> FetchResult:
        target_url = validate_fetch_url(
            job.url, allow_loopback=self.allow_loopback, skip_dns=True
        )
        auth_origin = (job.auth_scope_url or target_url) if job.account is not None else None
        if auth_origin and (not same_origin(target_url, auth_origin) or (
            urlsplit(target_url).scheme != "https" and not (
                self.allow_loopback and urlsplit(target_url).hostname in {"127.0.0.1", "::1", "localhost"}
            )
        )):
            raise FetchBlockedError("Credentialed browser target is outside its network scope.")
        timeout_ms = int(max(500, min(self.timeout_seconds, job.deadline - monotonic()) * 1000))
        context = browser.new_context(
            user_agent=self.user_agent,
            java_script_enabled=True,
            ignore_https_errors=False,
            service_workers="block",
        )
        warnings: list[dict[str, str]] = [
            {"code": "js_rendered", "message": "Rendered page with headless browser."}
        ]
        client = new_fetch_client()
        try:
            remaining_bytes = self.max_bytes
            requests_left = 40

            def _route_handler(route):
                nonlocal remaining_bytes, requests_left
                req = route.request
                blocked_resource = req.resource_type in _BLOCKED_RESOURCE_TYPES
                if self.enable_chart_ocr and req.resource_type == "image":
                    blocked_resource = False
                if (blocked_resource or req.method not in {"GET", "HEAD"}
                        or auth_origin and not same_origin(req.url, auth_origin)
                        or requests_left <= 0 or remaining_bytes <= 0):
                    route.abort()
                    return
                requests_left -= 1
                headers = scoped_headers(
                    req.url, account=job.account, auth_origin=auth_origin,
                    user_agent=self.user_agent,
                    extra_headers={key: req.headers[key] for key in ("accept", "origin") if key in req.headers},
                )
                try:
                    with stream_checked(
                        client, req.method, req.url, deadline=job.deadline, headers=headers,
                        timeout_seconds=self.timeout_seconds, allow_loopback=self.allow_loopback,
                    ) as upstream:
                        # The initial HTTP fetch resolves navigational redirects.
                        # Do not delegate redirects from rendered resources to Chromium.
                        if 300 <= upstream.status_code < 400:
                            route.abort()
                            return
                        body = bytearray()
                        for chunk in upstream.iter_bytes():
                            remaining_bytes -= len(chunk)
                            if remaining_bytes < 0 or monotonic() >= job.deadline:
                                route.abort()
                                return
                            body.extend(chunk)
                        route.fulfill(status=upstream.status_code, body=bytes(body), headers={
                            key: value for key, value in upstream.headers.items() if key in _RELAY_HEADERS
                        })
                except (URLSecurityError, TimeoutError, httpx.HTTPError):
                    route.abort()

            context.route("**/*", _route_handler)
            context.route_web_socket("**/*", lambda socket: socket.close())
            page = context.new_page()
            response = page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
            remaining_ms = int(max(0, min(2500, (job.deadline - monotonic()) * 1000)))
            if remaining_ms > 200:
                try:
                    page.wait_for_load_state("networkidle", timeout=remaining_ms)
                except Exception:
                    pass

            final_url = page.url or target_url
            try:
                final_url = validate_fetch_url(
                    final_url, allow_loopback=self.allow_loopback, skip_dns=True
                )
            except URLSecurityError as exc:
                raise FetchBlockedError(f"Blocked rendered destination: {exc}") from exc

            if auth_origin and not same_origin(final_url, auth_origin):
                raise FetchBlockedError("Rendered destination is outside the authorized origin.")
            html_text = page.content()
            if self.enable_chart_ocr:
                html_text, chart_warnings = self._chart_evidence(page, html_text, job.deadline)
                warnings.extend(chart_warnings)
            encoded_html = html_text.encode("utf-8")
            if len(encoded_html) > self.max_bytes:
                html_text = encoded_html[: self.max_bytes].decode("utf-8", errors="ignore")
                warnings.append({
                    "code": "truncated",
                    "message": "Rendered DOM exceeded configured byte budget.",
                })
            status_code = response.status if response is not None else 200
            login_required = status_code in (401, 403)
            if login_required:
                warnings.append({
                    "code": "login_required",
                    "message": "Authentication appears to be required for this resource.",
                })
            return FetchResult(
                requested_url=job.url,
                final_url=final_url,
                status_code=status_code,
                content_type="text/html; charset=utf-8",
                body=html_text,
                render_mode="playwright",
                login_required=login_required,
                warnings=tuple(warnings),
            )
        finally:
            try:
                context.close()
            finally:
                client.close()

    @staticmethod
    def _chart_evidence(page, html: str, deadline: float) -> tuple[str, list[dict[str, str]]]:
        selector = "figure canvas, figure img, figure svg, canvas[role=img]"
        candidates = page.locator(selector)
        charts = []
        partial = False
        for index in range(min(candidates.count(), 4)):
            target = candidates.nth(index)
            remaining = deadline - monotonic()
            if remaining < 1:
                partial = True
                break
            try:
                if target.locator("text, desc").count():
                    continue
                box = target.bounding_box(timeout=min(500, remaining * 1000))
                if not box or box["width"] * box["height"] > 2_000_000:
                    partial = True
                    continue
                screenshot = target.screenshot(timeout=min(1000, remaining * 1000), scale="css")
                text = transcribe_image(screenshot, deadline)
            except Exception:
                text = ""
            if text:
                charts.append((index, text, sha256(screenshot).hexdigest()))
            else:
                partial = True
        warnings = [{"code": "chart_ocr_partial"}] if partial or candidates.count() > 4 else []
        if not charts:
            return html, warnings
        soup = BeautifulSoup(html, "lxml")
        nodes = soup.select(selector)
        for index, text, digest in charts:
            if index >= len(nodes):
                continue
            evidence = soup.new_tag("pre")
            evidence.string = f"Chart OCR (image SHA-256 {digest})\n{text}"
            nodes[index].insert_after(evidence)
        return str(soup), [*warnings, {"code": "chart_ocr"}]

    def render(
        self,
        url: str,
        *,
        account: Mapping[str, str] | None = None,
        deadline: float | None = None,
        auth_scope_url: str | None = None,
    ) -> FetchResult:
        end = deadline if deadline is not None else monotonic() + self.timeout_seconds
        self._ensure_worker()
        future: Future = Future()
        self._jobs.put(_RenderJob(url=url, account=account, auth_scope_url=auth_scope_url, deadline=end, future=future))
        wait_for = max(0.1, end - monotonic())
        return future.result(timeout=wait_for)

    def close(self) -> None:
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            self._jobs.put(None)
            thread.join(timeout=3.0)
