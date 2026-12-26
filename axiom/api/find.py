"""Flask adapter for the published agent-search/1 find contract."""

from time import monotonic
from urllib.parse import urlsplit

from flask import Blueprint, current_app, request

from axiom.discovery import Discovery, DiscoveryBlocked, normalize_candidates, normalize_url
from axiom.multihop import FollowLink, expand
from axiom.ranking import CUTOFF, IDENTIFIER, LATEST, VERSION_CONTEXT, rank, tokenize, versions_in
from axiom.semantic import SemanticRanker, hybrid_order


def create_find_blueprint(discovery: Discovery, *, deadline_seconds: float = 15,
                          semantic: SemanticRanker | None = None,
                          follow_link: FollowLink | None = None) -> Blueprint:
    blueprint = Blueprint("axiom_find", __name__)

    @blueprint.after_request
    def prevent_response_caching(response):
        response.headers["Cache-Control"] = "no-store"
        return response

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
        search_origin = None
        if "source" in body:
            search_url = source.get("search_url") if isinstance(source, dict) else None
            normalized_search_url = normalize_url(search_url)
            if not normalized_search_url:
                return error("unsupported", "Expected an HTTP(S) search URL.", 400)
            search_origin = urlsplit(normalized_search_url)[:2]
        account = body.get("account")
        if "account" in body:
            fields = {"username", "password", "login_url", "cookie"}
            if not isinstance(account, dict) or set(account) != fields or not all(
                isinstance(value, str) for value in account.values()
            ):
                return error("unsupported", "Invalid account object.", 400)
        # Public discovery has no credential scope, even when a caller sends
        # an account field. Enforce the boundary before invoking any adapter.
        if search_url is None:
            account = None
        elif account and account["login_url"]:
            login_url = normalize_url(account["login_url"])
            if not login_url or urlsplit(login_url)[:2] != search_origin:
                return error("blocked", "Login URL is outside the search origin.", 403)
        if not query.strip():
            return {"results": []}
        try:
            candidates = normalize_candidates(
                discovery(query, search_url=search_url, account=account, deadline=end)
            )
            if account is not None:
                candidates = [
                    item for item in candidates if urlsplit(item.url)[:2] == search_origin
                ]
        except DiscoveryBlocked:
            return error("blocked", "Search is unavailable for this source.", 403)
        except (TimeoutError, OSError):
            current_app.logger.info("Search provider unavailable")
            return {"results": []}
        except Exception:
            current_app.logger.error("Search provider failed")
            return error("internal", "Search provider failed.", 500)
        ranked = rank(query, candidates, max_age_days=days)
        if follow_link and (len(ranked) < 3 or any(
            token in {"compare", "previous", "both", "versus"} for token in tokenize(query)
        )):
            seeds = [doc for doc, _ in ranked] or candidates
            try:
                additions = expand(query, seeds, follow_link, search_url=search_url, account=account,
                                   deadline=min(end, monotonic() + 4))
            except Exception:
                current_app.logger.warning("Link expansion unavailable")
            else:
                candidates = normalize_candidates([*additions, *candidates])
                ranked = rank(query, candidates, max_age_days=days)
        exact_search = (any(IDENTIFIER.search(token) for token in tokenize(query))
                        or VERSION_CONTEXT.search(query) and versions_in(query)
                        or days is not None or CUTOFF.search(query) or LATEST.search(query))
        if semantic and not exact_search:
            available = {candidate.url: candidate for candidate in candidates}
            reasons = {candidate.url: reason for candidate, reason in ranked}
            lexical = list(reasons)
            shortlist = [available[url] for url in dict.fromkeys([*lexical, *available])][:20]
            semantic_urls = semantic.search_bounded(
                query, shortlist, deadline=min(end, monotonic() + 1),
                private=account is not None or search_url is not None,
            )
            if semantic_urls:
                # Keep semantic-only candidates to the top five vector matches.
                fused = hybrid_order(query, lexical, semantic_urls, available)
                ranked = [(available[url], reasons.get(url, "Related to the query by semantic similarity."))
                          for url in fused]
        results = []
        for candidate, reason in ranked[:10]:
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
