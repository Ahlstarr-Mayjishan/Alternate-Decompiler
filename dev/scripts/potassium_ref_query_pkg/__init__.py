"""Modular AI Query Engine & Stdio MCP Server package."""
from .cli import main, run_cli_query
from .index import HEADER_LINES, MAX_SLICE_LINES, MCP_PROTOCOL_VERSION, VERSION, GameRefIndex, QueryError
from .mcp import MCP_TOOLS, serve_mcp
