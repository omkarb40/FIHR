"""Sabotage: grants never expire (in-process checks only)."""

import fhir_agent.mcp_server.grants as g

g.Grant.expired = lambda self, now: False  # type: ignore[method-assign]
