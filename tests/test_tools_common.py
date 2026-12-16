from __future__ import annotations

import logging

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from eve_mcp.tools.common import tool_guard


async def test_tool_guard_turns_unexpected_error_into_readable_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @tool_guard
    async def broken() -> dict[str, int]:
        raise KeyError("solar_system_id")

    with caplog.at_level(logging.ERROR), pytest.raises(ToolError, match="Interner Fehler"):
        await broken()
    assert "broken" in caplog.text
    assert "KeyError" in caplog.text
