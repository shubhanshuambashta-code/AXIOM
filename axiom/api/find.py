"""Flask adapter for the published agent-search/1 find contract."""

from time import monotonic

from flask import Blueprint, current_app, request

from axiom.discovery import Discovery, DiscoveryBlocked, normalize_candidates, normalize_url
from axiom.ranking import rank


def create_find_blueprint(discovery: Discovery, *, deadline_seconds: float = 15) -> Blueprint:
    blueprint = Blueprint("axiom_find", __name__)

    @blueprint.post("/find")
    def find():
        end = monotonic() + deadline_seconds
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or body.get("contract") != "agent-search/1":
            return error("unsupported", "Expected agent-search/1 JSON.", 400)
        query = body.get("query")
        if (not isinstance(query, str) or "role" not in body or "freshness" not in body
                or (body["role"] is not None and not isinstance(body["role"], str))):
            return error("unsupported", "Invalid query, role or freshness.", 400)
        freshness = body["freshness"]
        days = None
        if freshness is not None:
            days = freshness.get("max_age_days") if isinstance(freshness, dict) else None
            if type(days) is not int or days <= 0:
                return error("unsupported", "Expected a positive max_age_days.", 400)
        source = body.get("source")
        search_url = None
        if "source" in body:
            search_url = source.get("search_url") if isinstance(source, dict) else None
            if not normalize_url(search_url):
                return error("unsupported", "Expected an HTTP(S) search URL.", 400)
        account = body.get("account")
        if "account" in body:
            fields = {"username", "password", "login_url", "cookie"}
            if not isinstance(account, dict) or set(account) != fields or not all(
                isinstance(value, str) for value in account.values()
            ):
                return error("unsupported", "Invalid account object.", 400)
        if not query.strip():
            return {"results": []}
        try:
            candidates = normalize_candidates(
                discovery(query, search_url=search_url, account=account, deadline=end)
            )
        except DiscoveryBlocked:
            return error("blocked", "Search is unavailable for this source.", 403)
        except (TimeoutError, OSError):
            current_app.logger.info("Search provider unavailable")
            return {"results": []}
        except Exception:
            current_app.logger.error("Search provider failed")
            return error("internal", "Search provider failed.", 500)
        results = []
        for candidate, reason in rank(query, candidates, max_age_days=days)[:10]:
            result = {
                "url": candidate.url,
                "title": candidate.title,
                "date": candidate.published_at.isoformat() if candidate.published_at else None,
                "trust": 0.5,
                "why": reason,
            }
            if len(current_app.json.dumps({"results": [*results, result]}).encode("utf-8")) + 1 > 65536:
                break
            results.append(result)
        return {"results": results}

    return blueprint


def error(code: str, message: str, status: int):
    return {"error": {"code": code, "message": message}}, status
