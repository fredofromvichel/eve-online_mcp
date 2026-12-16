"""Registrierung aller MCP-Tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from eve_mcp.services import Services


def register_tools(server: MCPServer, services: Services) -> None:
    """Registriert alle Tools am Server (wird in späteren Schritten befüllt)."""
