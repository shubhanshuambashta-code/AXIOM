"""Vercel entry point for the public workspace and stateless MCP endpoint."""

from contextlib import asynccontextmanager
import os

from a2wsgi import WSGIMiddleware
from fastapi import FastAPI
import httpx
from mcp.server.transport_security import TransportSecuritySettings

from axiom.config import AxiomConfig
from axiom.mcp_server import create_mcp
from axiom.server import create_app

workspace = WSGIMiddleware(create_app(
    AxiomConfig(enable_playwright=False, enable_provenance=True),
    public_demo=True,
))

allowed_hosts = {
    "localhost:*", "127.0.0.1:*", "axiom-evidence-workspace.vercel.app",
    "axiom-evidence-workspace-shubhanshuambashta-code.vercel.app",
    *(os.environ[key] for key in (
        "VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL",
    ) if os.environ.get(key)),
}


def evidence_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="http://127.0.0.1",
        transport=httpx.ASGITransport(app=workspace),
        trust_env=False,
    )


connector = create_mcp(
    "http://127.0.0.1",
    client_factory=evidence_client,
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(allowed_hosts),
        allowed_origins=sorted(
            f"{'http' if host.endswith(':*') else 'https'}://{host}" for host in allowed_hosts
        ),
    ),
)
mcp_app = connector.streamable_http_app()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with connector.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Keep the SDK's /mcp route ahead of the Flask workspace catch-all mount.
app.router.routes.extend(mcp_app.routes)
app.mount("/", workspace)
