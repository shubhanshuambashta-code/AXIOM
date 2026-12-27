"""Integrated AXIOM Flask server wiring /find, /inspect, and /open."""

import argparse
import atexit
from dataclasses import replace
from pathlib import Path

from flask import Flask, render_template, request
import httpx
from werkzeug.exceptions import HTTPException

from axiom.adapters import SafeFollowLink, SafeSiteDiscovery
from axiom.api.find import create_find_blueprint
from axiom.api.inspect import create_inspect_blueprint
from axiom.api.open import create_open_blueprint
from axiom.api.schemas import error_response
from axiom.config import AxiomConfig
from axiom.discovery import DiscoveryRouter
from axiom.documentation_sources import SQLiteDocumentation
from axiom.primary_sources import FederalRegisterDiscovery, PyPIDiscovery
from axiom.product_sources import ManufacturerDiscovery
from axiom.providers import PublicDiscovery, RepositoryDiscovery, ScholarlyDiscovery, WebDiscovery, WikipediaDiscovery
from axiom.service import WebPipeline


def create_app(
    config: AxiomConfig | None = None,
    *,
    pipeline: WebPipeline | None = None,
    public_client: httpx.Client | None = None,
    discovery_override=None,
    public_demo: bool = False,
) -> Flask:
    cfg = config or AxiomConfig.from_env()
    own_pipeline = pipeline is None
    web = pipeline or WebPipeline(cfg)

    own_http = public_client is None
    http_client = public_client or httpx.Client(trust_env=False)

    if discovery_override is not None:
        discovery = discovery_override
    else:
        public_discovery = PublicDiscovery(
            WikipediaDiscovery(http_client, cfg.user_agent),
            ScholarlyDiscovery(http_client, cfg.user_agent),
            RepositoryDiscovery(http_client, cfg.user_agent),
            regulatory=FederalRegisterDiscovery(http_client, cfg.user_agent),
            packages=PyPIDiscovery(http_client, cfg.user_agent),
            manufacturer=ManufacturerDiscovery(http_client, cfg.user_agent),
            documentation=SQLiteDocumentation(),
            web=WebDiscovery(http_client, cfg.user_agent, cfg.brave_search_key) if cfg.brave_search_key else None,
        )
        site_discovery = SafeSiteDiscovery(web) if cfg.enable_site_discovery else None
        discovery = DiscoveryRouter(public=public_discovery, site=site_discovery)

    follow_link = SafeFollowLink(web) if cfg.enable_multihop else None

    semantic = None
    if cfg.model_dir:
        try:
            from axiom.semantic import BgeEncoder, SemanticRanker

            semantic = SemanticRanker(BgeEncoder(cfg.model_dir))
        except Exception:
            semantic = None

    app = Flask(__name__)

    @app.before_request
    def protect_hosted_access():
        if public_demo and request.method == "POST" and request.path in {"/find", "/inspect", "/open"}:
            body = request.get_json(silent=True)
            if isinstance(body, dict) and "account" in body:
                return error_response("blocked", "Use a local AXIOM instance for credentialed sources.", 403)
        return None

    @app.after_request
    def prevent_evidence_caching(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        status = exc.code or 500
        if status == 403:
            return error_response("blocked", "The request was blocked.", status)
        if status == 404:
            return error_response("not_found", "The requested route was not found.", status)
        if status < 500:
            return error_response("unsupported", "The request is not supported.", status)
        return error_response("internal", "The request could not be completed.", status)

    @app.errorhandler(Exception)
    def handle_unexpected_error(_):
        app.logger.error("Unhandled engine request error")
        return error_response("internal", "The request could not be completed.", 500)

    app.register_blueprint(
        create_find_blueprint(
            discovery,
            deadline_seconds=cfg.request_deadline_seconds,
            semantic=semantic,
            follow_link=follow_link,
        )
    )
    app.register_blueprint(create_inspect_blueprint(web, cfg))
    app.register_blueprint(create_open_blueprint(web, cfg))

    @app.get("/")
    def workspace():
        return render_template("workspace.html", public_demo=public_demo)

    @app.get("/connect-ai")
    def connect_ai():
        return render_template(
            "ai.html", mcp_endpoint=f"https://{request.host}/mcp" if public_demo else None
        )

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "contract": "agent-search/1",
            "features": {
                "playwright": cfg.enable_playwright,
                "cache": cfg.enable_cache,
                "injection_guard": cfg.enable_injection_guard,
                "token_budget": cfg.enable_token_budget,
                "evidence_scalpel": cfg.enable_evidence_scalpel,
                "provenance": cfg.enable_provenance,
                "site_discovery": cfg.enable_site_discovery,
                "multihop": cfg.enable_multihop,
                "semantic": semantic is not None,
            },
        }

    def _cleanup() -> None:
        if own_pipeline:
            web.close()
        if own_http:
            http_client.close()

    app.extensions["axiom_cleanup"] = _cleanup
    app.extensions["axiom_pipeline"] = web
    app.extensions["axiom_config"] = cfg
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the integrated AXIOM agent-search/1 server.")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--user-agent", default=None)
    parser.add_argument("--model-dir", type=Path, default=None)
    parser.add_argument("--allow-loopback", action="store_true")
    parser.add_argument("--no-playwright", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--no-injection-guard", action="store_true")
    parser.add_argument("--no-token-budget", action="store_true")
    parser.add_argument("--no-scalpel", action="store_true")
    parser.add_argument("--provenance", action="store_true")
    args = parser.parse_args()

    cfg = AxiomConfig.from_env()
    overrides = {}
    if args.host is not None:
        overrides["host"] = args.host
    if args.port is not None:
        overrides["port"] = args.port
    if args.user_agent is not None:
        overrides["user_agent"] = args.user_agent
    if args.model_dir is not None:
        overrides["model_dir"] = args.model_dir
    if args.allow_loopback:
        overrides["allow_loopback"] = True
    if args.no_playwright:
        overrides["enable_playwright"] = False
    if args.no_cache:
        overrides["enable_cache"] = False
    if args.no_injection_guard:
        overrides["enable_injection_guard"] = False
    if args.no_token_budget:
        overrides["enable_token_budget"] = False
    if args.no_scalpel:
        overrides["enable_evidence_scalpel"] = False
    if args.provenance:
        overrides["enable_provenance"] = True
    if overrides:
        cfg = replace(cfg, **overrides)

    app = create_app(cfg)
    atexit.register(app.extensions["axiom_cleanup"])
    app.run(host=cfg.host, port=cfg.port, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
