"""Shared agent-search/1 request validation and response helpers."""

from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any

from axiom.browser.security import same_origin
from axiom.discovery import normalize_url

CONTRACT = "agent-search/1"
ACCOUNT_FIELDS = frozenset({"username", "password", "login_url", "cookie"})
ERROR_CODES = {"unsupported", "blocked", "not_found", "internal"}
_WARNING_MAP = {
    "login_required": ("login_required", "Authentication is required for this source."),
    "not_found": ("not_found", "The requested evidence was not found."),
    "outdated": ("outdated", "The available source may be outdated."),
    "truncated": ("partial", "The response was trimmed to fit its budget."),
    "chart_ocr": ("other", "Some chart labels were transcribed by optical character recognition."),
    "chart_ocr_partial": ("partial", "Optical character recognition could not read all chart images."),
    "pdf_ocr": ("other", "Some PDF text was transcribed by optical character recognition."),
    "pdf_ocr_unavailable": ("partial", "Optical character recognition could not process all eligible pages."),
    "pdf_missing_text": ("partial", "One or more PDF pages had no extractable text."),
    "partial": ("partial", "Only part of the requested source was available."),
    "js_rendered": ("other", "The source was rendered in a browser."),
    "js_render_unavailable": ("partial", "Browser rendering was unavailable."),
    "js_escalation_reason": ("other", "The original page required JavaScript rendering."),
    "cross_origin_redirect": ("other", "Request credentials were excluded from a redirect."),
}


class SchemaError(ValueError):
    """Raised when an incoming API request violates agent-search/1."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class InspectRequest:
    url: str
    query: str
    role: str | None = None
    account: dict[str, str] | None = None


@dataclass(frozen=True)
class OpenRequest:
    url: str
    slice_id: str
    query: str | None = None
    role: str | None = None
    account: dict[str, str] | None = None
    max_tokens: int | None = None


def error_response(code: str, message: str, status: int) -> tuple[dict[str, Any], int]:
    if code not in ERROR_CODES:
        return {"error": {"code": "internal", "message": "The request could not be completed."}}, status
    return {"error": {"code": code, "message": message}}, status


def public_warnings(warnings) -> list[dict[str, str]]:
    """Project internal diagnostics to the contract without echoing source text."""
    shaped = {}
    for warning in warnings:
        if not isinstance(warning, Mapping):
            continue
        code = warning.get("code", "")
        if not isinstance(code, str):
            code = ""
        if code == "injection" or code.startswith("prompt_injection"):
            key = ("injection", "Potential prompt injection was detected in the source.")
        else:
            key = _WARNING_MAP.get(code, ("other", "An additional source warning was recorded."))
        shaped[key] = {"code": key[0], "detail": key[1]}
    return list(shaped.values())


def validate_account(body: dict[str, Any], source_url: str) -> dict[str, str] | None:
    if "account" not in body:
        return None
    account = body["account"]
    if (
        not isinstance(account, dict)
        or set(account) != ACCOUNT_FIELDS
        or not all(isinstance(value, str) for value in account.values())
    ):
        raise SchemaError("unsupported", "Invalid account object.", 400)
    if account["login_url"] and not same_origin(account["login_url"], source_url):
        raise SchemaError("blocked", "Login URL is outside the requested source origin.", 403)
    return dict(account)


def _validate_optional_str(value: Any, name: str, *, max_len: int = 2000) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > max_len:
        raise SchemaError("unsupported", f"Invalid {name} field.", 400)
    return value


def parse_inspect_request(body: Any) -> InspectRequest:
    if not isinstance(body, dict) or body.get("contract") != CONTRACT:
        raise SchemaError("unsupported", "Expected agent-search/1 JSON.", 400)
    raw_url = body.get("url")
    url = normalize_url(raw_url)
    if not url:
        raise SchemaError("unsupported", "Expected an HTTP(S) URL.", 400)
    query = _validate_optional_str(body.get("query"), "query", max_len=2000)
    if query is None:
        raise SchemaError("unsupported", "Expected a string query.", 400)
    role = _validate_optional_str(body.get("role"), "role", max_len=200)
    account = validate_account(body, url)
    return InspectRequest(url=url, query=query, role=role, account=account)


def parse_open_request(body: Any) -> OpenRequest:
    if not isinstance(body, dict) or body.get("contract") != CONTRACT:
        raise SchemaError("unsupported", "Expected agent-search/1 JSON.", 400)
    raw_url = body.get("url")
    url = normalize_url(raw_url)
    if not url:
        raise SchemaError("unsupported", "Expected an HTTP(S) URL.", 400)
    slice_id = body.get("slice_id")
    if not isinstance(slice_id, str) or not (1 <= len(slice_id.strip()) <= 200):
        raise SchemaError("unsupported", "Expected a valid slice_id.", 400)
    query = _validate_optional_str(body.get("query"), "query", max_len=2000)
    role = _validate_optional_str(body.get("role"), "role", max_len=200)
    account = validate_account(body, url)
    max_tokens = None
    for key in ("max_tokens", "budget_tokens"):
        if key in body and body[key] is not None:
            val = body[key]
            if type(val) is not int or val <= 0:
                raise SchemaError("unsupported", f"Expected a positive integer {key}.", 400)
            max_tokens = min(val, 64000)
            break
    return OpenRequest(
        url=url,
        slice_id=slice_id,
        query=query,
        role=role,
        account=account,
        max_tokens=max_tokens,
    )
