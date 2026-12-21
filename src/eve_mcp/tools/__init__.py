"""Registrierung aller MCP-Tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from eve_mcp.services import Services


def register_tools(server: MCPServer, services: Services) -> None:
    from eve_mcp.tools.capabilities import register_capability_tools
    from eve_mcp.tools.character import register_character_tools
    from eve_mcp.tools.character_more import register_character_more_tools
    from eve_mcp.tools.fit import register_fit_tools
    from eve_mcp.tools.universe import register_universe_tools
    from eve_mcp.tools.writes import register_write_tools

    register_character_tools(server, services)
    register_character_more_tools(server, services)
    register_fit_tools(server, services)
    register_universe_tools(server, services)
    register_capability_tools(server, services)
    register_write_tools(server, services)
