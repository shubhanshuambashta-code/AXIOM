"""Test-only process for validating the official runner's local check."""

import argparse

from flask import Flask, request

from axiom.api.find import create_find_blueprint
from axiom.discovery import Candidate


URL = "https://fixture.example/axiom-runner"
SLICE = "runner-fixture"


def app_for_runner() -> Flask:
    app = Flask(__name__)
    app.register_blueprint(create_find_blueprint(
        lambda *args, **kwargs: [Candidate(URL, "AXIOM runner fixture", "Public test data")]
    ))

    @app.post("/inspect")
    def inspect_fixture():
        body = request.get_json()
        if body.get("contract") != "agent-search/1" or body.get("url") != URL:
            return {"error": {"code": "not_found", "message": "Unknown test source."}}, 404
        return {"outline": [{"slice_id": SLICE, "kind": "section", "title": "Fixture", "tokens": 3}],
                "warnings": []}

    @app.post("/open")
    def open_fixture():
        body = request.get_json()
        if body.get("contract") != "agent-search/1" or body.get("url") != URL or body.get("slice_id") != SLICE:
            return {"error": {"code": "not_found", "message": "Unknown test slice."}}, 404
        return {"slice_id": SLICE, "kind": "section", "content": "Public test data",
                "date": None, "warnings": []}

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    app_for_runner().run(host="127.0.0.1", port=parser.parse_args().port)
