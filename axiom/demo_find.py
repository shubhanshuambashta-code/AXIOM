"""Local Member 1 demo for the public discovery path."""

import argparse

from flask import Flask
import httpx

from axiom.api.find import create_find_blueprint
from axiom.discovery import DiscoveryRouter
from axiom.providers import WikipediaDiscovery


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--user-agent", required=True, help="Descriptive Wikimedia user agent with contact")
    options = parser.parse_args()
    with httpx.Client(trust_env=False) as client:
        app = Flask(__name__)
        app.register_blueprint(create_find_blueprint(
            DiscoveryRouter(WikipediaDiscovery(client, options.user_agent))
        ))
        app.run(host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    main()
