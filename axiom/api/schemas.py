"""Shared agent-search/1 request validation and response helpers."""

from dataclasses import dataclass
from typing import Any

from axiom.discovery import normalize_url

CONTRACT = "agent-search/1"
ACCOUNT_FIELDS = frozenset({"username", "password", "login_url", "cookie"})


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
    query: str | None = None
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
    return {"error": {"code": code, "message": message}}, status


def validate_account(body: dict[str, Any]) -> dict[str, str] | None:
    if "account" not in body or body["account"] is None:
        return None
    account = body["account"]
    if (
        not isinstance(account, dict)
        or set(account) != ACCOUNT_FIELDS
        or not all(isinstance(value, str) for value in account.values())
    ):
        raise SchemaError("unsupported", "Invalid account object.", 400)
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
    role = _validate_optional_str(body.get("role"), "role", max_len=200)
    account = validate_account(body)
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
    account = validate_account(body)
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
