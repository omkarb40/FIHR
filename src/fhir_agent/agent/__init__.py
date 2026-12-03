"""The agent: a thin MCP-client tool-calling loop with a pluggable LLM backend (D-011, D-030).

The agent is NOT a trust boundary. Patient scope is enforced by the MCP server (mcp_server/); the
agent only sees what the server returns for its grant. Citation checks here are a quality report.
"""
