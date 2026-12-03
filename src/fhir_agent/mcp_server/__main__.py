"""`python -m fhir_agent.mcp_server [--transport stdio|streamable-http] [--port 8765]`"""

from __future__ import annotations

import argparse
import logging
import sys

from fhir_agent.mcp_server.server import Settings, build_server


def main() -> None:
    ap = argparse.ArgumentParser(description="Read-only, patient-scoped FHIR MCP server (synthetic data).")
    ap.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    # httpx logs every request URL (patient ids included) at INFO; hosts such as Claude Desktop keep server
    # stderr in their log files. The audit log is the record of access, so keep transport logs quiet.
    for noisy in ("httpx", "httpcore", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = Settings.from_env(args.transport, host=args.host, port=args.port)
    if args.transport == "stdio" and not settings.stdio_grant_token:
        logging.warning("FHIR_MCP_GRANT_TOKEN is not set: every tool call will be denied.")
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        sys.exit("Refusing to listen beyond localhost: grants are simulated and HAPI has no auth.")
    server = build_server(settings)
    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
