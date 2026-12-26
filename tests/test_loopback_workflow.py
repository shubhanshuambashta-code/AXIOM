"""Exercise the shared API and a controlled upstream over real HTTP."""

from contextlib import contextmanager
from threading import Thread

from flask import Flask, request
import httpx
from werkzeug.serving import WSGIRequestHandler, make_server

from axiom.config import AxiomConfig
from axiom.server import create_app


class QuietHandler(WSGIRequestHandler):
    def log(self, *args):
        pass


@contextmanager
def serve(app):
    with make_server("127.0.0.1", 0, app, request_handler=QuietHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_shared_workflow_and_failures_over_http():
    origin = Flask("synthetic_origin")
    observed_queries = []
    marker = "The collection contains fourteen blue tiles."

    @origin.get("/search")
    def search():
        if request.cookies.get("fixture") != "allowed":
            return "Authentication required", 401
        if not request.args.get("term"):
            return '<form action="/search?topic=paint&amp;topic=stock"><input name="term" type="search"></form>'
        observed_queries.append((request.args["term"], request.args.getlist("topic")))
        return '<article><a href="/inventory">Blue Tiles</a><p>Inventory of the tile collection.</p></article>'

    @origin.get("/inventory")
    def inventory():
        if request.cookies.get("fixture") != "allowed":
            return "Authentication required", 401
        return f"<main><h2>Inventory</h2><p>{marker}</p></main>"

    @origin.get("/binary")
    def binary():
        return b"fixture", 200, {"Content-Type": "application/octet-stream"}

    engine = create_app(AxiomConfig(allow_loopback=True, enable_playwright=False))
    try:
        with serve(origin) as site, serve(engine) as base:
            with httpx.Client(base_url=base, trust_env=False, timeout=10) as client:
                contract = {"contract": "agent-search/1"}
                account = {"username": "", "password": "", "login_url": "", "cookie": "fixture=allowed"}

                def post(route, body, status=200):
                    response = client.post(route, json={**contract, **body})
                    assert response.status_code == status
                    assert response.headers.get("Cache-Control") == "no-store"
                    return response.json()

                search_request = {"query": "Blue Tiles", "role": None, "freshness": None,
                                  "source": {"search_url": site + "/search"}}
                found = post("/find", {**search_request, "account": account})
                assert found["results"][0]["url"] == site + "/inventory"
                assert observed_queries == [("Blue Tiles", ["paint", "stock"])]
                dest = {"url": found["results"][0]["url"]}
                outline = post("/inspect", {**dest, "query": "Inventory", "account": account})
                assert "warnings" in outline
                slice_id = next(row["slice_id"] for row in outline["outline"] if row["title"] == "Inventory")
                opened = post("/open", {**dest, "slice_id": slice_id, "account": account})
                assert opened["slice_id"] == slice_id and marker in opened["content"]

                assert post("/find", search_request, 403)["error"]["code"] == "blocked"
                assert post("/find", {"query": "Blue Tiles"}, 400)["error"]["code"] == "unsupported"
                assert post("/inspect", dest, 400)["error"]["code"] == "unsupported"
                assert post("/inspect", {"url": site + "/missing", "query": "Inventory"},
                            404)["error"]["code"] == "not_found"
                assert post("/inspect", {"url": site + "/binary", "query": "Inventory"},
                            400)["error"]["code"] == "unsupported"
                assert post("/open", {**dest, "slice_id": "unknown", "account": account},
                            404)["error"]["code"] == "not_found"
                denied = post("/open", {**dest, "slice_id": slice_id}, 403)
                assert denied["error"]["code"] == "blocked" and "content" not in denied
    finally:
        engine.extensions["axiom_cleanup"]()
