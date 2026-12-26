"""Local Member 1 demo for the public discovery path."""

import argparse
from pathlib import Path

from flask import Flask
import httpx

from axiom.api.find import create_find_blueprint
from axiom.discovery import DiscoveryRouter
from axiom.providers import PublicDiscovery, RepositoryDiscovery, ScholarlyDiscovery, WikipediaDiscovery
from axiom.primary_sources import FederalRegisterDiscovery, PyPIDiscovery
from axiom.semantic import BgeEncoder, SemanticRanker


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--user-agent", required=True, help="Descriptive Wikimedia user agent with contact")
    parser.add_argument("--model-dir", type=Path, help="Enable hybrid ranking with local BGE ONNX assets")
    options = parser.parse_args()
    semantic = None
    if options.model_dir:
        try:
            semantic = SemanticRanker(BgeEncoder(options.model_dir))
        except Exception:
            print("Optional semantic model unavailable. Using BM25.")
    with httpx.Client(trust_env=False) as client:
        app = Flask(__name__)
        app.register_blueprint(create_find_blueprint(
            DiscoveryRouter(PublicDiscovery(
                WikipediaDiscovery(client, options.user_agent),
                ScholarlyDiscovery(client, options.user_agent),
                RepositoryDiscovery(client, options.user_agent),
                regulatory=FederalRegisterDiscovery(client, options.user_agent),
                packages=PyPIDiscovery(client, options.user_agent),
            )), semantic=semantic
        ))
        app.run(host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    main()
