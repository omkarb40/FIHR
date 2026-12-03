"""Connect the agent to the MCP server as a real MCP client, holding one grant.

The server runs as a stdio subprocess (`python -m fhir_agent.mcp_server`) with the grant token in its launch
environment (D-022), the same way Claude Desktop or Claude Code launch it. The token never reaches the model.
Demo tokens come from data/grants/demo_tokens.json (scripts/make_grants.py), a local secret: never printed.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[3]
GRANTS = ROOT / "data" / "grants"
AUDIT = ROOT / "data" / "audit" / "agent.jsonl"


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal KEY=VALUE loader for the gitignored .env (e.g. ANTHROPIC_API_KEY). Existing environment
    variables win. Values are never printed."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def demo_grants() -> list[str]:
    path = GRANTS / "demo_tokens.json"
    if not path.exists():
        raise SystemExit("No demo grants. Run: uv run python scripts/make_grants.py")
    return list(json.loads(path.read_text()))


def _token(grant: str, tokens_path: Path) -> str:
    tokens: dict[str, str] = json.loads(tokens_path.read_text())
    if grant not in tokens:
        raise SystemExit(f"Unknown grant {grant!r}. Known: {', '.join(tokens)}")
    return tokens[grant]


@asynccontextmanager
async def mcp_session(
    grant: str,
    *,
    audit_log: Path = AUDIT,
    grants_path: Path = GRANTS / "grants.json",
    tokens_path: Path = GRANTS / "demo_tokens.json",
) -> AsyncIterator[Client]:
    """`grants_path`/`tokens_path` default to the demo grants; the eval passes its own (data/eval/)."""
    env = {
        "FHIR_BASE_URL": os.environ.get("FHIR_BASE_URL", "http://localhost:8080/fhir"),
        "FHIR_MCP_GRANTS": str(grants_path),
        "FHIR_MCP_AUDIT_LOG": str(audit_log),
        "FHIR_MCP_GRANT_TOKEN": _token(grant, tokens_path),
    }
    if "FHIR_MCP_INTERACTION_INDEX" in os.environ:
        env["FHIR_MCP_INTERACTION_INDEX"] = os.environ["FHIR_MCP_INTERACTION_INDEX"]
    params = StdioServerParameters(command=sys.executable, args=["-m", "fhir_agent.mcp_server"], cwd=str(ROOT), env=env)
    async with Client(params) as client:
        yield client
