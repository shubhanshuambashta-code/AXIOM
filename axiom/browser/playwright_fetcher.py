"""Thread-safe Playwright worker with reusable browser and isolated auth contexts."""

from collections.abc import Mapping
from concurrent.futures import Future
from dataclasses import dataclass
import queue
import threading
from time import monotonic
from urllib.parse import urlsplit

from axiom.browser.http_fetcher import FetchBlockedError, FetchResult
from axiom.browser.security import (
    URLSecurityError,
    auth_origin_for,
    parse_cookie_header,
    same_origin,
    validate_fetch_url,
)

_BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font", "websocket"})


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
        skip_dns: bool = False,
    ):
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.allow_loopback = allow_loopback
        self.skip_dns = skip_dns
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
            launch_args = ["--disable-dev-shm-usage", "--no-sandbox"]
            last_exc = None
            for channel in (None, "chrome", "msedge"):
                try:
                    kwargs = {"headless": True, "args": launch_args}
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
            job.url, allow_loopback=self.allow_loopback, skip_dns=self.skip_dns
        )
        auth_origin = auth_origin_for(job.account, job.auth_scope_url or target_url) if job.account else None
        timeout_ms = int(max(500, min(self.timeout_seconds, job.deadline - monotonic()) * 1000))
        context = browser.new_context(
            user_agent=self.user_agent,
            java_script_enabled=True,
            ignore_https_errors=False,
        )
        warnings: list[dict[str, str]] = [
            {"code": "js_rendered", "message": "Rendered page with headless browser."}
        ]
        try:
            if job.account and auth_origin and same_origin(target_url, auth_origin):
                cookies_dict = parse_cookie_header(job.account.get("cookie", ""))
                if cookies_dict:
                    parsed = urlsplit(auth_origin)
                    context.add_cookies([
                        {
                            "name": name,
                            "value": value,
                            "url": f"{parsed.scheme}://{parsed.netloc}/",
                        }
                        for name, value in cookies_dict.items()
                    ])

            page = context.new_page()

            def _route_handler(route):
                req = route.request
                if req.resource_type in _BLOCKED_RESOURCE_TYPES:
                    route.abort()
                    return
                try:
                    validate_fetch_url(
                        req.url,
                        allow_loopback=self.allow_loopback,
                        skip_dns=self.skip_dns,
                    )
                except URLSecurityError:
                    route.abort()
                    return
                if auth_origin and not same_origin(req.url, auth_origin):
                    headers = {
                        k: v for k, v in req.headers.items()
                        if k.lower() not in {"cookie", "authorization"}
                    }
                    route.continue_(headers=headers)
                    return
                route.continue_()

            page.route("**/*", _route_handler)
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
                    final_url, allow_loopback=self.allow_loopback, skip_dns=self.skip_dns
                )
            except URLSecurityError as exc:
                raise FetchBlockedError(f"Blocked rendered destination: {exc}") from exc

            html_text = page.content()
            if len(html_text.encode("utf-8")) > self.max_bytes:
                html_text = html_text[: self.max_bytes // 2]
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
            context.close()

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
