"""Flask blueprint implementing the agent-search/1 POST /open endpoint."""

from time import monotonic

from flask import Blueprint, current_app, request

from axiom.api.schemas import SchemaError, error_response, parse_open_request, public_warnings
from axiom.browser.http_fetcher import FetchBlockedError, FetchNotFoundError
from axiom.config import AxiomConfig
from axiom.extraction.evidence_extractor import extract_evidence
from axiom.extraction.provenance import build_passport
from axiom.intelligence.injection_guard import screen_content
from axiom.service import WebPipeline


def create_open_blueprint(pipeline: WebPipeline, config: AxiomConfig) -> Blueprint:
    blueprint = Blueprint("axiom_open", __name__)

    @blueprint.post("/open")
    def open_slice():
        deadline = monotonic() + config.request_deadline_seconds
        try:
            req = parse_open_request(request.get_json(silent=True))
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
            current_app.logger.info("Open fetch timed out or failed")
            return error_response("internal", "Could not retrieve the requested source in time.", 504)
        except Exception:
            current_app.logger.error("Open pipeline failed")
            return error_response("internal", "Internal error opening slice.", 500)

        # Enforce strict access restriction when remote page requires authentication.
        if snapshot.login_required:
            return error_response("blocked", "Authentication required to access this slice.", 403)

        target_slice = next((sl for sl in snapshot.slices if sl.slice_id == req.slice_id), None)
        if target_slice is None:
            return error_response("not_found", "Requested slice_id was not found in this snapshot.", 404)

        budget = req.max_tokens if req.max_tokens is not None else config.default_open_token_budget
        content, extraction_type, truncated = extract_evidence(
            target_slice,
            query=req.query,
            max_tokens=budget,
            use_scalpel=config.enable_evidence_scalpel,
            use_token_budget=config.enable_token_budget,
        )

        warnings = list(snapshot.warnings)
        if truncated:
            warnings.append({
                "code": "truncated",
                "message": "Evidence trimmed to fit token budget.",
            })

        injection_status = "clean"
        if config.enable_injection_guard:
            screened = screen_content(content, hidden_segments=snapshot.hidden_segments)
            content = screened.cleaned_text
            injection_status = screened.status
            warnings.extend(screened.warnings)

        payload: dict = {
            "slice_id": target_slice.slice_id,
            "kind": target_slice.kind,
            "content": content,
            "date": snapshot.published_date,
            "warnings": public_warnings(warnings),
        }

        if config.enable_provenance:
            passport = build_passport(
                source_url=snapshot.final_url,
                snapshot_id=snapshot.snapshot_id,
                slice_id=target_slice.slice_id,
                fetched_at_epoch=snapshot.fetched_at,
                render_mode=snapshot.render_mode,
                version_info=snapshot.versions,
                extraction_type=extraction_type,
                content_hash=snapshot.content_hash,
                injection_status=injection_status,
            )
            payload["provenance"] = {
                **passport.to_dict(),
                "section_path": [part[:200] for part in target_slice.path[-16:]],
            }

        # Guarantee strict UTF-8 byte ceiling (262,144 bytes per official runner).
        encoded_len = len(current_app.json.dumps(payload).encode("utf-8")) + 1
        if encoded_len > config.max_open_bytes:
            payload["warnings"] = public_warnings([*warnings, {"code": "truncated"}])
            payload["content"] = ""
            if len(current_app.json.dumps(payload).encode("utf-8")) + 1 > config.max_open_bytes:
                return error_response("internal", "Could not fit the response within its byte budget.", 500)
            # Check the actual serialized prefix. A code point can occupy
            # several bytes or JSON escape characters.
            low, high = 0, len(content)
            while low < high:
                mid = (low + high + 1) // 2
                payload["content"] = content[:mid]
                if len(current_app.json.dumps(payload).encode("utf-8")) + 1 <= config.max_open_bytes:
                    low = mid
                else:
                    high = mid - 1
            payload["content"] = content[:low]

        return payload

    return blueprint
