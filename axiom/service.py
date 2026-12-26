"""Shared web fetching, parsing, caching, and snapshot service."""

from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic, time

from axiom.browser.adaptive_fetcher import AdaptiveFetcher
from axiom.browser.http_fetcher import FetchBlockedError, FetchNotFoundError, SafeHttpFetcher
from axiom.browser.playwright_fetcher import PlaywrightFetcher
from axiom.browser.security import URLSecurityError, auth_scope_id, same_origin
from axiom.config import AxiomConfig
from axiom.extraction.document_parser import parse_document
from axiom.extraction.pdf_parser import parse_pdf
from axiom.extraction.section_tree import DocumentSlice, build_slices, serialize_document
from axiom.storage.cache import CachedSnapshot, SnapshotCache, compute_content_hash, make_snapshot_id


@dataclass(frozen=True)
class SnapshotView:
    snapshot_id: str
    requested_url: str
    final_url: str
    auth_scope: str
    render_mode: str
    status_code: int
    content_hash: str
    fetched_at: float
    title: str
    published_date: str | None
    versions: tuple[str, ...]
    hidden_segments: tuple[str, ...]
    links: tuple[dict[str, str], ...]
    slices: tuple[DocumentSlice, ...]
    warnings: tuple[dict[str, str], ...]
    login_required: bool
    from_cache: bool


def _to_view(
    snapshot: CachedSnapshot,
    *,
    requested_url: str,
    login_required: bool = False,
    from_cache: bool = False,
) -> SnapshotView:
    doc = snapshot.document_json
    slices = tuple(DocumentSlice.from_dict(s) for s in doc.get("slices", []))
    return SnapshotView(
        snapshot_id=snapshot.snapshot_id,
        requested_url=requested_url,
        final_url=snapshot.final_url,
        auth_scope=snapshot.auth_scope,
        render_mode=snapshot.render_mode,
        status_code=snapshot.status_code,
        content_hash=snapshot.content_hash,
        fetched_at=snapshot.fetched_at,
        title=doc.get("title", ""),
        published_date=snapshot.published_date,
        versions=tuple(doc.get("versions", ())),
        hidden_segments=tuple(doc.get("hidden_segments", ())),
        links=tuple(doc.get("links", ())),
        slices=slices,
        warnings=tuple(snapshot.warnings),
        login_required=login_required,
        from_cache=from_cache,
    )


class WebPipeline:
    """Coordinates adaptive fetching, parsing, section trees, and SQLite caching."""

    def __init__(
        self,
        config: AxiomConfig,
        *,
        fetcher: AdaptiveFetcher | None = None,
        cache: SnapshotCache | None = None,
    ):
        self.config = config
        if fetcher is not None:
            self.fetcher = fetcher
        else:
            http_fetcher = SafeHttpFetcher(
                user_agent=config.user_agent,
                timeout_seconds=config.http_timeout_seconds,
                max_bytes=config.max_response_bytes,
                max_redirects=config.max_redirects,
                allow_loopback=config.allow_loopback,
            )
            pw_fetcher = (
                PlaywrightFetcher(
                    user_agent=config.user_agent,
                    timeout_seconds=config.playwright_timeout_seconds,
                    enable_chart_ocr=config.enable_chart_ocr,
                    max_bytes=config.max_response_bytes,
                    allow_loopback=config.allow_loopback,
                )
                if config.enable_playwright
                else None
            )
            self.fetcher = AdaptiveFetcher(
                http_fetcher,
                pw_fetcher,
                enable_playwright=config.enable_playwright,
            )
        if cache is not None and cache.path != ":memory:":
            raise ValueError("The shared pipeline requires an in-memory snapshot cache.")
        if cache is not None:
            self.cache = cache
        elif config.enable_cache:
            self.cache = SnapshotCache(":memory:", ttl_seconds=config.cache_ttl_seconds)
        else:
            self.cache = None

    def get_snapshot(
        self,
        url: str,
        *,
        account: Mapping[str, str] | None = None,
        auth_scope_url: str | None = None,
        deadline: float | None = None,
        bypass_cache: bool = False,
    ) -> SnapshotView:
        end = deadline if deadline is not None else monotonic() + self.config.request_deadline_seconds
        try:
            if account and auth_scope_url and not same_origin(url, auth_scope_url):
                raise URLSecurityError("Fetch target is outside the authorized origin.")
            scope = auth_scope_id(account, auth_scope_url or url)
        except URLSecurityError as exc:
            raise FetchBlockedError(str(exc)) from exc
        run_id = self.config.benchmark_run_id

        if self.cache is not None and self.config.enable_cache and not bypass_cache:
            cached = self.cache.get(url, auth_scope=scope, run_id=run_id)
            if cached is not None:
                is_login = cached.status_code in (401, 403) or any(
                    w.get("code") == "login_required" for w in cached.warnings
                )
                return _to_view(cached, requested_url=url, login_required=is_login, from_cache=True)

        result = self.fetcher.fetch(
            url,
            account=account,
            deadline=end,
            auth_scope_url=auth_scope_url,
        )
        warnings_list = [dict(w) for w in result.warnings]
        source = result.body
        if result.pdf_bytes is not None:
            source = result.pdf_bytes
            pdf_available = not result.login_required and result.status_code < 400
            if pdf_available and any(w["code"] == "truncated" for w in warnings_list):
                raise FetchBlockedError("PDF exceeds the byte budget.", code="unsupported", status=400)
            parsed, pdf_warnings = parse_pdf(
                result.final_url, source if pdf_available else None, end,
                enable_ocr=self.config.enable_pdf_ocr,
            )
            warnings_list.extend(pdf_warnings)
        else:
            parsed = parse_document(result.final_url, source, content_type=result.content_type)
        content_hash = compute_content_hash(source)
        snapshot_id = make_snapshot_id(result.final_url, scope, run_id, content_hash)
        slices = build_slices(parsed, snapshot_id=snapshot_id) if parsed.blocks or result.pdf_bytes is None else []
        doc_json = serialize_document(parsed, slices)

        # Do not cache transient error pages other than storing snapshot for slice consistency.
        if self.cache is not None and self.config.enable_cache and result.status_code < 500:
            saved = self.cache.put(
                url=url,
                final_url=result.final_url,
                auth_scope=scope,
                run_id=run_id,
                render_mode=result.render_mode,
                status_code=result.status_code,
                raw_html=source,
                published_date=parsed.published_date,
                document_json=doc_json,
                warnings=warnings_list,
            )
            return _to_view(
                saved,
                requested_url=url,
                login_required=result.login_required,
                from_cache=False,
            )

        ephemeral = CachedSnapshot(
            snapshot_id=snapshot_id,
            url=url,
            final_url=result.final_url,
            auth_scope=scope,
            run_id=run_id,
            render_mode=result.render_mode,
            status_code=result.status_code,
            content_hash=content_hash,
            fetched_at=time(),
            published_date=parsed.published_date,
            raw_html=source,
            document_json=doc_json,
            warnings=warnings_list,
        )
        return _to_view(
            ephemeral,
            requested_url=url,
            login_required=result.login_required,
            from_cache=False,
        )

    def close(self) -> None:
        self.fetcher.close()
        if self.cache is not None:
            self.cache.close()


__all__ = ["WebPipeline", "SnapshotView", "FetchBlockedError", "FetchNotFoundError"]
