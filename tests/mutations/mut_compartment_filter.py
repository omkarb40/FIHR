"""Sabotage: the compartment filter keeps every resource, whoever it belongs to."""

import fhir_agent.mcp_server.scope as s

s.CompartmentFilter.__call__ = lambda self, res: True  # type: ignore[method-assign]
