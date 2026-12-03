"""Print connection settings for a demo grant, for Claude Desktop or Claude Code.

  desktop      writes data/client_configs/claude_desktop_<grant>.json: an `mcpServers` entry with absolute
               paths and the grant token in `env` (Claude Desktop starts servers without your shell env).
               Merge it into ~/Library/Application Support/Claude/claude_desktop_config.json yourself,
               then fully quit and reopen Claude Desktop. This script never edits that file.
  code-stdio   prints the shell line that exports the token for the project's .mcp.json entry.
  code-http    prints a `claude mcp add --transport http` command for a running HTTP server.

The token is a local demo secret: files are written with mode 600 under gitignored data/.
  token        prints only the raw token, for `$(...)` in your own shell.

Usage: uv run python scripts/client_config.py desktop|code-stdio|code-http|token [--grant clinician-a]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("client", choices=("desktop", "code-stdio", "code-http", "token"))
    ap.add_argument("--grant", default="clinician-a")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    tokens = json.loads((ROOT / "data" / "grants" / "demo_tokens.json").read_text())
    if args.grant not in tokens:
        sys.exit(f"unknown grant {args.grant!r}; have {sorted(tokens)}")
    token = tokens[args.grant]

    if args.client == "desktop":
        entry = {
            "mcpServers": {
                f"fhir-scoped-{args.grant}": {
                    "command": str(ROOT / ".venv" / "bin" / "python"),
                    "args": ["-m", "fhir_agent.mcp_server"],
                    "env": {
                        "FHIR_BASE_URL": "http://localhost:8080/fhir",
                        "FHIR_MCP_GRANTS": str(ROOT / "data" / "grants" / "grants.json"),
                        "FHIR_MCP_AUDIT_LOG": str(ROOT / "data" / "audit" / "audit.jsonl"),
                        "FHIR_MCP_GRANT_TOKEN": token,
                    },
                }
            }
        }
        out = ROOT / "data" / "client_configs" / f"claude_desktop_{args.grant}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(entry, indent=2) + "\n")
        out.chmod(0o600)
        print(f"Wrote {out} (contains the demo token; mode 600).")
        print("Merge its mcpServers entry into ~/Library/Application Support/Claude/claude_desktop_config.json,")
        print("then fully quit and reopen Claude Desktop.")
    elif args.client == "token":
        print(token)  # for $(...) in your own shell; never logged by the server
    elif args.client == "code-stdio":
        print("# In the shell you start `claude` from (the project .mcp.json expands ${FHIR_MCP_GRANT_TOKEN}):")
        print(f'export FHIR_MCP_GRANT_TOKEN="$(uv run python scripts/client_config.py token --grant {args.grant})"')
    else:
        print("# 1. Start the server:")
        print(f"uv run python -m fhir_agent.mcp_server --transport streamable-http --port {args.port}")
        print("# 2. Register it (local scope; Claude Code stores the header in ~/.claude.json):")
        print(
            f"claude mcp add --transport http fhir-scoped-http http://127.0.0.1:{args.port}/mcp "
            f'--header "Authorization: Bearer $(uv run python scripts/client_config.py token --grant {args.grant})"'
        )


if __name__ == "__main__":
    main()
