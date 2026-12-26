"""Flask blueprint implementing the agent-search/1 POST /inspect endpoint."""

from time import monotonic

from flask import Blueprint, current_app, request

from axiom.api.schemas import SchemaError, error_response, parse_inspect_request, public_warnings
from axiom.browser.http_fetcher import FetchBlockedError, FetchNotFoundError
from axiom.config import AxiomConfig
from axiom.extraction.section_tree import build_outline
from axiom.service import WebPipeline


def create_inspect_blueprint(pipeline: WebPipeline, config: AxiomConfig) -> Blueprint:
    blueprint = Blueprint("axiom_inspect", __name__)

    @blueprint.post("/inspect")
    def inspect_url():
        deadline = monotonic() + config.request_deadline_seconds
        try:
            req = parse_inspect_request(request.get_json(silent=True))
        except SchemaError as exc:
            return error_response(exc.code, exc.message, exc.status)

        try:
            snapshot = pipeline.get_snapshot(
                req.url,
                account=req.account,
                deadline=deadline,
            )
        except FetchBlockedError as exc:
            return error_response(exc.code, "Could not fetch the requested source.", exc.status)
        except FetchNotFoundError:
            return error_response("not_found", "Requested source was not found.", 404)
        except (TimeoutError, OSError):
            current_app.logger.info("Inspect fetch timed out or failed")
            return error_response("internal", "Could not retrieve the requested source in time.", 504)
        except Exception:
            current_app.logger.error("Inspect pipeline failed")
            return error_response("internal", "Internal error inspecting source.", 500)

        warnings = public_warnings(snapshot.warnings)
        outline = build_outline(
            list(snapshot.slices),
            query=req.query,
            max_slices=config.max_outline_slices,
            max_bytes=config.max_inspect_bytes,
        )

        # Guarantee strict UTF-8 byte ceiling (65,536 bytes per official runner).
        payload = {"outline": outline, "warnings": warnings}
        while (
            len(outline) > 1
            and len(current_app.json.dumps(payload).encode("utf-8")) + 1 > config.max_inspect_bytes
        ):
            outline.pop()
            payload = {"outline": outline, "warnings": warnings}

        if len(current_app.json.dumps(payload).encode("utf-8")) + 1 > config.max_inspect_bytes:
            # Trim warnings as last resort while keeping at least one slice ID.
            payload["warnings"] = warnings[:2]

        return payload

    return blueprint
