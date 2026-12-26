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

def _fixture_pdf(*pages):
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=300, height=200)
        if text is None:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({
                NameObject("/F1"): DictionaryObject({
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }),
            }),
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 150 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    target = BytesIO()
    writer.write(target)
    return target.getvalue()


def test_authorized_pdf_and_structured_html_over_http():
    from hashlib import sha256

    origin = Flask("extraction_fixture")
    pdf = _fixture_pdf("Annual report cover", "Amber inventory totals 47 pallets.", None)

    @origin.get("/search")
    def search():
        return """<main><a href="/report.pdf">Amber inventory report</a>
            <a href="/discussion">Amber shipment discussion</a></main>"""

    @origin.get("/report.pdf")
    def report():
        if request.cookies.get("fixture") != "allowed":
            return b"", 401, {"Content-Type": "application/pdf"}
        return pdf, 200, {"Content-Type": "application/pdf"}

    @origin.get("/broken.pdf")
    def broken():
        return b"invalid", 200, {"Content-Type": "application/pdf"}

    @origin.get("/scan.pdf")
    def scan():
        return _fixture_pdf(None), 200, {"Content-Type": "application/pdf"}

    @origin.get("/discussion")
    def discussion():
        return """<main><h1>Amber shipments</h1>
          <h2>Shipment table</h2>
          <table><thead><tr><th>Depot</th><th>Pallets</th></tr></thead>
            <tbody><tr><th>North</th><td>47</td></tr></tbody></table>
          <h2>Monthly chart</h2>
          <figure><svg role="img"><title>Monthly volumes</title>
            <desc>March: 42 pallets. April: 47 pallets.</desc>
            <text>March</text><text>April</text><text hidden>discard me</text>
          </svg><figcaption>Amber shipment volume</figcaption></figure>
          <h2>Discussion</h2><div role="log"><div role="list">
            <div role="listitem"><span itemprop="author">Riley</span>
              <time datetime="2026-04-02T10:30:00Z">April 2</time>
              <p>The shipment is ready for pickup.</p></div>
            <div role="listitem"><span itemprop="author">Morgan</span>
              <p>Pickup is scheduled for Friday.</p></div>
          </div></div></main>"""

    engine = create_app(AxiomConfig(allow_loopback=True, enable_playwright=False, enable_provenance=True))
    try:
        with serve(origin) as site, serve(engine) as base:
            with httpx.Client(base_url=base, trust_env=False, timeout=10) as client:
                def post(path, status=200, **body):
                    res = client.post(path, json={"contract": "agent-search/1", **body})
                    assert res.status_code == status, res.text
                    assert res.headers["Cache-Control"] == "no-store"
                    return res.json()

                account = {"username": "", "password": "", "login_url": "", "cookie": "fixture=allowed"}
                results = post("/find", query="Amber inventory report", role=None, freshness=None,
                               source={"search_url": site + "/search"}, account=account)["results"]
                pdf_url = next(result["url"] for result in results if result["url"].endswith("/report.pdf"))
                outline = post("/inspect", url=pdf_url, query="Amber inventory", account=account)
                assert outline["outline"][0]["title"] == "Page 2"
                assert any(w["code"] == "partial" for w in outline["warnings"])
                page_id = outline["outline"][0]["slice_id"]
                opened = post("/open", url=pdf_url, slice_id=page_id, account=account)
                assert opened["content"] == "Amber inventory totals 47 pallets."
                assert opened["provenance"]["source_url"] == pdf_url
                assert opened["provenance"]["section_path"] == ["Page 2"]
                assert opened["provenance"]["content_hash"] == sha256(pdf).hexdigest()
                post("/open", 403, url=pdf_url, slice_id=page_id)
                assert post("/inspect", url=pdf_url, query="Amber inventory")["outline"] == []
                assert post("/inspect", url=site + "/scan.pdf", query="text")["outline"] == []
                post("/inspect", 400, url=site + "/broken.pdf", query="text")

                url = site + "/discussion"
                outline = post("/inspect", url=url, query="Amber shipments")["outline"]
                slices = {entry["title"]: entry["slice_id"] for entry in outline}
                assert "| North | 47 |" in post("/open", url=url, slice_id=slices["Shipment table"])["content"]
                chart = post("/open", url=url, slice_id=slices["Monthly chart"])["content"]
                assert "March: 42 pallets. April: 47 pallets." in chart
                assert "Amber shipment volume" in chart and "discard me" not in chart
                title = next(title for title in slices if title.startswith("Message 1"))
                assert "Riley" in title and "2026-04-02T10:30:00Z" in title
                message = post("/open", url=url, slice_id=slices[title])
                assert "The shipment is ready for pickup." in message["content"]
                assert "Pickup is scheduled for Friday." not in message["content"]
    finally:
        engine.extensions["axiom_cleanup"]()


def test_rendered_search_and_evidence_over_http():
    import pytest

    pytest.importorskip("playwright.sync_api")
    origin = Flask("rendering_fixture")

    @origin.get("/search")
    def search():
        return """<main id="app">Loading</main><script>
            document.querySelector('#app').innerHTML =
                '<a href="/dashboard">Quarterly inventory dashboard</a>';
            </script>"""

    @origin.get("/dashboard")
    def dashboard():
        return """<main><h1>Quarterly inventory</h1>
            <table><thead><tr><th>Depot</th><th>Units</th></tr></thead><tbody></tbody></table>
            <figure><svg role="img"></svg><figcaption>Quarterly inventory chart</figcaption></figure>
            <script>
                fetch('/counts').then(response => response.json()).then(data => {
                    document.querySelector('tbody').innerHTML = '<tr><td>West</td><td>' +
                        data.units + '</td></tr>';
                    const label = document.createElementNS('http://www.w3.org/2000/svg', 'text');
                    label.textContent = 'West: ' + data.units + ' units';
                    document.querySelector('svg').append(label);
                });
            </script></main>"""

    @origin.get("/counts")
    def counts():
        return {"units": 63}

    engine = create_app(AxiomConfig(allow_loopback=True, enable_provenance=True))
    try:
        with serve(origin) as site, serve(engine) as base:
            with httpx.Client(base_url=base, trust_env=False, timeout=20) as client:
                def post(path, **body):
                    res = client.post(path, json={"contract": "agent-search/1", **body})
                    assert res.status_code == 200, res.text
                    return res.json()

                found = post("/find", query="Quarterly inventory dashboard", role=None, freshness=None,
                             source={"search_url": site + "/search"})
                assert found["results"][0]["url"] == site + "/dashboard"
                url = found["results"][0]["url"]
                outline = post("/inspect", url=url, query="West inventory")
                assert any("rendered in a browser" in w["detail"] for w in outline["warnings"])
                opened = post("/open", url=url, slice_id=outline["outline"][0]["slice_id"])
                assert "| West | 63 |" in opened["content"]
                assert "West: 63 units" in opened["content"]
                assert opened["provenance"]["render_mode"] == "playwright"
    finally:
        engine.extensions["axiom_cleanup"]()


def test_scanned_pdf_ocr_over_http():
    from hashlib import sha256
    from io import BytesIO

    import pytest

    pytest.importorskip("pypdfium2")
    pytest.importorskip("rapidocr_onnxruntime")
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1100, 350), "white")
    font = ImageFont.load_default(size=65)
    draw = ImageDraw.Draw(image)
    for row, word in enumerate(("ORCHARD", "INVENTORY", "47")):
        draw.text((70, 20 + row * 100), word, font=font, fill="black")
    target = BytesIO()
    image.save(target, format="PDF", resolution=144)
    original = target.getvalue()

    origin = Flask("scan_fixture")

    @origin.get("/scan.pdf")
    def scan():
        return original, 200, {"Content-Type": "application/pdf"}

    engine = create_app(AxiomConfig(allow_loopback=True, enable_pdf_ocr=True, enable_provenance=True))
    try:
        with serve(origin) as site, serve(engine) as base:
            with httpx.Client(base_url=base, trust_env=False, timeout=20) as client:
                request_body = {"contract": "agent-search/1", "url": site + "/scan.pdf"}
                response = client.post("/inspect", json={**request_body, "query": "orchard inventory"})
                assert response.status_code == 200, response.text
                [page] = response.json()["outline"]
                assert page["title"] == "Page 1"
                response = client.post("/open", json={**request_body, "slice_id": page["slice_id"]})
                assert response.status_code == 200, response.text
                evidence = response.json()
                assert evidence["content"].split() == ["ORCHARD", "INVENTORY", "47"]
                assert any("optical character recognition" in warning["detail"] for warning in evidence["warnings"])
                assert evidence["provenance"]["content_hash"] == sha256(original).hexdigest()
                assert evidence["provenance"]["section_path"] == ["Page 1"]
    finally:
        engine.extensions["axiom_cleanup"]()


def test_credentialed_javascript_uses_only_authorized_origin():
    import pytest

    pytest.importorskip("playwright.sync_api")
    origin = Flask("credentialed_js")
    outside = Flask("out_of_scope")
    outside_requests = []
    api_accounts = []

    @outside.get("/capture")
    def capture():
        outside_requests.append(True)
        return ""

    @origin.get("/secret-data")
    def secret_data():
        api_accounts.append(request.cookies.get("fixture"))
        if request.cookies.get("fixture") != "allowed":
            return "Denied", 401
        return {"label": "Authorized rendering returned 27 crates."}

    @origin.get("/login")
    def login():
        return """<form method="post"><input name="username"><input type="password" name="password"></form>"""

    @origin.post("/login")
    def sign_in():
        if request.form.get("username") != "synthetic" or request.form.get("password") != "test-only":
            return "Denied", 401
        return "", 200, {"Set-Cookie": "fixture=allowed; HttpOnly; Path=/"}

    @origin.get("/search")
    def search():
        if request.cookies.get("fixture") != "allowed":
            return "Denied", 401
        return '<a href="/dashboard">Crate dashboard</a>'

    engine = create_app(AxiomConfig(allow_loopback=True, enable_provenance=True))
    try:
        with serve(outside) as other:
            @origin.get("/dashboard")
            def dashboard():
                if request.cookies.get("fixture") != "allowed":
                    return "Denied", 401
                return f"""<main id="app">Loading</main><script>
                  fetch('/secret-data').then(r => r.json()).then(data => {{
                    document.querySelector('main').textContent = data.label;
                  }});
                  fetch('{other}/capture').catch(() => {{}});
                  fetch('/capture', {{method: 'POST'}}).catch(() => {{}});
                  </script>"""

            @origin.post("/capture")
            def write_capture():
                outside_requests.append(True)
                return ""

            with serve(origin) as site, serve(engine) as base:
                with httpx.Client(base_url=base, trust_env=False, timeout=20) as client:
                    def post(path, status=200, **data):
                        result = client.post(path, json={"contract": "agent-search/1", **data})
                        assert result.status_code == status, result.text
                        return result.json()

                    account = {"username": "synthetic", "password": "test-only",
                               "login_url": site + "/login", "cookie": ""}
                    found = post("/find", query="Crate dashboard", role=None, freshness=None,
                                 source={"search_url": site + "/search"}, account=account)
                    url = found["results"][0]["url"]
                    assert url == site + "/dashboard"
                    outline = post("/inspect", url=url, query="crates", account=account)["outline"]
                    opened = post("/open", url=url, slice_id=outline[0]["slice_id"], account=account)
                    assert "Authorized rendering returned 27 crates." in opened["content"]
                    assert opened["provenance"]["render_mode"] == "playwright"
                    post("/open", 403, url=url, slice_id=outline[0]["slice_id"])
                    assert api_accounts == ["allowed"]
                    assert outside_requests == []
    finally:
        engine.extensions["axiom_cleanup"]()


def test_pixel_only_canvas_chart_over_http():
    import pytest

    pytest.importorskip("playwright.sync_api")
    pytest.importorskip("rapidocr_onnxruntime")
    origin = Flask("pixel_chart")

    @origin.get("/chart")
    def chart():
        return """<main><h1>Inventory chart</h1><figure>
          <canvas width="700" height="310"></canvas>
          <figcaption>Monthly inventory</figcaption></figure>
          <script>
          const ctx = document.querySelector('canvas').getContext('2d');
          ctx.fillStyle = 'white';
          ctx.fillRect(0, 0, 700, 310);
          ctx.fillStyle = 'black';
          ctx.font = 'bold 56px Arial';
          ctx.fillText('ORCHARD', 40, 85);
          ctx.fillText('47', 40, 165);
          ctx.fillStyle = 'blue';
          ctx.fillRect(40, 190, 470, 50);
          </script></main>"""

    engine = create_app(AxiomConfig(allow_loopback=True, enable_chart_ocr=True, enable_provenance=True))
    try:
        with serve(origin) as site, serve(engine) as base:
            with httpx.Client(base_url=base, trust_env=False, timeout=20) as client:
                request_body = {"contract": "agent-search/1", "url": site + "/chart"}
                response = client.post("/inspect", json={**request_body, "query": "inventory"})
                assert response.status_code == 200, response.text
                chart_slice = response.json()["outline"][0]["slice_id"]
                response = client.post("/open", json={**request_body, "slice_id": chart_slice})
                assert response.status_code == 200, response.text
                evidence = response.json()
                assert "ORCHARD\n47" in evidence["content"]
                assert "image SHA-256" in evidence["content"]
                assert "Monthly inventory" in evidence["content"]
                assert any("chart labels" in warning["detail"] for warning in evidence["warnings"])
    finally:
        engine.extensions["axiom_cleanup"]()


def test_mcp_client_can_research_and_open_cited_evidence():
    import asyncio
    import json
    from pathlib import Path
    import sys

    import pytest

    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from axiom.discovery import Candidate

    origin = Flask("mcp_source")

    @origin.get("/report")
    def report():
        return "<h1>Inventory</h1><p>The sample inventory contains 47 pallets.</p>"

    with serve(origin) as source:
        url = source + "/report"
        engine = create_app(
            AxiomConfig(allow_loopback=True, enable_playwright=False, enable_provenance=True),
            discovery_override=lambda *args, **kwargs: [Candidate(url, "Inventory", "Sample inventory")],
        )
        try:
            with serve(engine) as base:
                async def exercise():
                    launcher = Path(__file__).resolve().parents[1] / "axiom_mcp.py"
                    params = StdioServerParameters(
                        command=sys.executable, args=[str(launcher), "--api-url", base],
                    )
                    async with stdio_client(params) as (reader, writer):
                        async with ClientSession(reader, writer) as session:
                            await session.initialize()
                            listing = await session.list_tools()
                            assert {tool.name for tool in listing.tools} == {
                                "axiom_find", "axiom_inspect", "axiom_open", "axiom_research",
                            }
                            answer = await session.call_tool("axiom_research", {"query": "Inventory"})
                            assert not answer.isError
                            structured = answer.structuredContent
                            assert json.loads(answer.content[0].text) == structured
                            [article] = structured["inspected"]
                            [excerpt] = article["passages"]
                            assert article["source"]["url"] == url
                            assert "47 pallets" in excerpt["content"]
                            assert excerpt["provenance"]["source_url"] == url
                            opened = await session.call_tool(
                                "axiom_open", {"url": url, "slice_id": excerpt["slice_id"]},
                            )
                            assert not opened.isError
                            assert opened.structuredContent["content"] == excerpt["content"]

                asyncio.run(exercise())
        finally:
            engine.extensions["axiom_cleanup"]()
