"""Statische Prüfungen der nginx-Beispielkonfiguration (SPEC §6: IPs in Logs anonymisieren)."""

from __future__ import annotations

import re
from pathlib import Path

CONF = Path(__file__).resolve().parents[1] / "deploy" / "nginx" / "eve-mcp.conf.example"


def server_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    for match in re.finditer(r"^server\s*\{", text, flags=re.MULTILINE):
        depth, end = 0, match.start()
        for end in range(match.end() - 1, len(text)):
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            if depth == 0:
                break
        blocks.append(text[match.start() : end + 1])
    return blocks


def test_every_server_block_logs_anonymized() -> None:
    blocks = server_blocks(CONF.read_text(encoding="utf-8"))
    assert len(blocks) == 2
    for block in blocks:
        assert re.search(r"^\s*access_log\s+\S+\s+eve_mcp_anon;", block, flags=re.MULTILINE), block[:80]
