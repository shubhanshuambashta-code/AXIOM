"""HTTP-first adaptive fetcher that escalates to Playwright for JS shells."""

from collections.abc import Mapping
from dataclasses import replace
import re
from time import monotonic

from bs4 import BeautifulSoup

from axiom.browser.http_fetcher import FetchResult, SafeHttpFetcher
from axiom.browser.playwright_fetcher import PlaywrightFetcher
from axiom.browser.security import same_origin

_SPA_MOUNT_IDS = frozenset({"root", "app", "__next", "__nuxt", "svelte", "ember-application"})
_LOADING_PATTERN = re.compile(
    r"\b(loading\.{0,3}|please wait|fetching data|enable javascript|requires javascript|"
    r"javascript is required|initializing)\b",
    re.I,
)
_NOSCRIPT_JS_WARNING = re.compile(r"enable javascript|javascript (is )?required", re.I)


def needs_js_rendering(result: FetchResult) -> tuple[bool, str]:
    """Heuristically detect whether an HTTP response is an incomplete JS shell."""
    ctype = (result.content_type or "").split(";", 1)[0].strip().lower()
    if ctype and ctype not in {"text/html", "application/xhtml+xml"}:
        return False, ""
    if result.login_required or result.status_code >= 400:
        return False, ""
    html_text = result.body or ""
    if not html_text.strip():
        return True, "empty_body"
    if "<script" not in html_text.lower():
        return False, ""

    soup = BeautifulSoup(html_text, "lxml")
    noscript_text = " ".join(tag.get_text(" ", strip=True) for tag in soup.find_all("noscript"))
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    body = soup.body or soup
    visible_text = " ".join(body.get_text(" ", strip=True).split())
    text_len = len(visible_text)

    if _NOSCRIPT_JS_WARNING.search(noscript_text) and text_len < 300:
        return True, "noscript_js_warning"

    # Common SPA mount containers left empty or placeholder-filled
    for mount_id in _SPA_MOUNT_IDS:
        node = soup.find(id=mount_id)
        if node is not None:
            mount_text = " ".join(node.get_text(" ", strip=True).split())
            if len(mount_text) < 120:
                return True, f"empty_spa_mount:{mount_id}"

    # Very low meaningful text despite significant HTML + scripts
    if text_len < 80 and len(html_text) > 500:
        return True, "low_text_ratio"

    # Placeholder loading messages dominating body text
    if text_len < 220 and _LOADING_PATTERN.search(visible_text):
        return True, "loading_placeholder"

    for log in body.select('[role="log"]'):
        if not log.get_text(strip=True):
            return True, "empty_discussion_log"
    for graphic in body.select("figure svg"):
        if not graphic.find(["text", "desc", "title"]) and not graphic.find(["path", "rect", "use", "image", "circle", "line", "polygon", "polyline", "ellipse"]):
            return True, "empty_svg_chart"

    # Empty data tables whose rows are hydrated via JS
    for table in body.find_all("table"):
        headers = table.find_all("th")
        tbody = table.find("tbody")
        rows = tbody.find_all("tr") if tbody else table.find_all("tr")
        data_rows = [r for r in rows if r.find("td")]
        if headers and not data_rows:
            return True, "empty_table_shell"

    return False, ""


class AdaptiveFetcher:
    """Fetches over HTTP first, escalating to Playwright only when needed."""

    def __init__(
        self,
        http_fetcher: SafeHttpFetcher,
        playwright_fetcher: PlaywrightFetcher | None = None,
        *,
        enable_playwright: bool = True,
    ):
        self.http_fetcher = http_fetcher
        self.playwright_fetcher = playwright_fetcher
        self.enable_playwright = enable_playwright

    def fetch(
        self,
        url: str,
        *,
        account: Mapping[str, str] | None = None,
        deadline: float | None = None,
        auth_scope_url: str | None = None,
        force_js: bool = False,
    ) -> FetchResult:
        end = deadline if deadline is not None else monotonic() + 15.0
        result = self.http_fetcher.fetch(
            url, account=account, deadline=end, auth_scope_url=auth_scope_url
        )
        should_render, reason = (True, "forced") if force_js else needs_js_rendering(result)
        if (not should_render and self.playwright_fetcher is not None
                and getattr(self.playwright_fetcher, "enable_chart_ocr", False)):
            ctype = result.content_type.split(";", 1)[0].lower()
            if ctype in {"text/html", "application/xhtml+xml"} and re.search(
                r"<canvas\b|<figure\b[\s\S]*?<(?:img|svg)\b", result.body, re.I,
            ):
                should_render, reason = True, "chart_capture"
        if not should_render or result.pdf_bytes is not None or result.login_required or result.status_code >= 400:
            return result
        scope = auth_scope_url or url
        if account is not None and (
            not result.session_cookie or not same_origin(result.final_url, scope)
        ):
            return replace(result, warnings=(*result.warnings, {"code": "js_render_unavailable"}))
        if (not self.enable_playwright or self.playwright_fetcher is None
                or monotonic() + 1.0 >= end):
            return replace(result, warnings=(*result.warnings, {"code": "js_render_unavailable"}))
        try:
            rendered = self.playwright_fetcher.render(
                result.final_url,
                account={"cookie": result.session_cookie} if account is not None else None,
                deadline=end,
                auth_scope_url=scope,
            )
            extra_warnings = list(rendered.warnings)
            if reason:
                extra_warnings.append({
                    "code": "js_escalation_reason",
                    "message": reason,
                })
            return FetchResult(
                requested_url=result.requested_url,
                final_url=rendered.final_url,
                status_code=rendered.status_code,
                content_type=rendered.content_type,
                body=rendered.body,
                render_mode="playwright",
                headers=result.headers,
                login_required=rendered.login_required or result.login_required,
                warnings=tuple(extra_warnings),
            )
        except Exception:
            fallback_warnings = (
                *result.warnings,
                {
                    "code": "js_render_unavailable",
                    "message": f"Playwright fallback skipped ({reason}); using HTTP response.",
                },
            )
            return FetchResult(
                requested_url=result.requested_url,
                final_url=result.final_url,
                status_code=result.status_code,
                content_type=result.content_type,
                body=result.body,
                render_mode="http",
                headers=result.headers,
                login_required=result.login_required,
                warnings=fallback_warnings,
            )

    def close(self) -> None:
        if self.playwright_fetcher is not None:
            self.playwright_fetcher.close()
