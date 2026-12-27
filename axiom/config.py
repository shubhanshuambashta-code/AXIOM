"""Configuration and feature flags for the integrated AXIOM server."""

from dataclasses import dataclass, field
import os
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, value)


def _env_float(name: str, default: float, *, minimum: float = 0.1) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    return max(minimum, value)


@dataclass(frozen=True)
class AxiomConfig:
    """Runtime settings and independently toggleable feature flags."""

    host: str = "127.0.0.1"
    port: int = 8787
    user_agent: str = "AXIOM/0.2 (https://github.com/shubhanshuambashta-code/AXIOM)"
    request_deadline_seconds: float = 15.0
    http_timeout_seconds: float = 8.0
    playwright_timeout_seconds: float = 10.0
    max_response_bytes: int = 5 * 1024 * 1024
    max_redirects: int = 5
    allow_loopback: bool = False
    # Compatibility fields. Live fetches always validate DNS and shared
    # snapshots always stay in memory.
    skip_dns_check: bool = False
    cache_path: str = ":memory:"
    cache_ttl_seconds: int = 300
    benchmark_run_id: str = "default"

    default_open_token_budget: int = 2000
    max_find_bytes: int = 65536
    max_inspect_bytes: int = 65536
    max_open_bytes: int = 262144
    max_outline_slices: int = 200

    # Feature flags for ablation testing and fast rollback
    enable_playwright: bool = True
    enable_pdf_ocr: bool = False
    enable_chart_ocr: bool = False
    enable_cache: bool = True
    enable_injection_guard: bool = True
    enable_token_budget: bool = True
    enable_provenance: bool = False
    enable_evidence_scalpel: bool = True
    enable_site_discovery: bool = True
    enable_multihop: bool = True
    model_dir: Path | None = None
    brave_search_key: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "AxiomConfig":
        model_raw = os.getenv("AXIOM_MODEL_DIR", "").strip()
        return cls(
            host=os.getenv("AXIOM_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("AXIOM_PORT", 8787, minimum=1),
            user_agent=os.getenv(
                "AXIOM_USER_AGENT",
                "AXIOM/0.2 (https://github.com/shubhanshuambashta-code/AXIOM)",
            ).strip()
            or "AXIOM/0.2 (https://github.com/shubhanshuambashta-code/AXIOM)",
            request_deadline_seconds=_env_float("AXIOM_DEADLINE_SECONDS", 15.0),
            http_timeout_seconds=_env_float("AXIOM_HTTP_TIMEOUT", 8.0),
            playwright_timeout_seconds=_env_float("AXIOM_PLAYWRIGHT_TIMEOUT", 10.0),
            max_response_bytes=_env_int("AXIOM_MAX_RESPONSE_BYTES", 5 * 1024 * 1024, minimum=65536),
            max_redirects=_env_int("AXIOM_MAX_REDIRECTS", 5, minimum=0),
            allow_loopback=_env_bool("AXIOM_ALLOW_LOOPBACK", False),
            cache_ttl_seconds=_env_int("AXIOM_CACHE_TTL", 300, minimum=0),
            benchmark_run_id=os.getenv("AXIOM_RUN_ID", "default").strip() or "default",
            default_open_token_budget=_env_int("AXIOM_OPEN_TOKEN_BUDGET", 2000, minimum=128),
            enable_playwright=_env_bool("AXIOM_ENABLE_PLAYWRIGHT", True),
            enable_pdf_ocr=_env_bool("AXIOM_ENABLE_PDF_OCR", False),
            enable_chart_ocr=_env_bool("AXIOM_ENABLE_CHART_OCR", False),
            enable_cache=_env_bool("AXIOM_ENABLE_CACHE", True),
            enable_injection_guard=_env_bool("AXIOM_ENABLE_INJECTION_GUARD", True),
            enable_token_budget=_env_bool("AXIOM_ENABLE_TOKEN_BUDGET", True),
            enable_provenance=_env_bool("AXIOM_ENABLE_PROVENANCE", False),
            enable_evidence_scalpel=_env_bool("AXIOM_ENABLE_EVIDENCE_SCALPEL", True),
            enable_site_discovery=_env_bool("AXIOM_ENABLE_SITE_DISCOVERY", True),
            enable_multihop=_env_bool("AXIOM_ENABLE_MULTIHOP", True),
            model_dir=Path(model_raw) if model_raw else None,
            brave_search_key=os.getenv("AXIOM_BRAVE_SEARCH_API_KEY", "").strip(),
        )
