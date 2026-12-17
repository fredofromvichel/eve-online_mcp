"""Die README-Dateien müssen die angeforderten Scopes exakt auflisten (EVE-App muss passen)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from eve_mcp.sso import SCOPES

ROOT = Path(__file__).parents[1]


def _scope_block(text: str) -> list[str]:
    match = re.search(r"Permissions \(Scopes\).*?```text\n(.*?)```", text, re.DOTALL)
    assert match, "Scope-Liste nicht gefunden"
    return [line.strip() for line in match.group(1).splitlines() if line.strip()]


@pytest.mark.parametrize("name", ["README.md", "README.en.md"])
def test_readme_lists_exactly_requested_scopes(name: str) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    assert _scope_block(text) == list(SCOPES)
    assert f" {len(SCOPES)} " in text


@pytest.mark.parametrize(("name", "other"), [("README.md", "README.en.md"), ("README.en.md", "README.md")])
def test_readmes_link_each_other(name: str, other: str) -> None:
    head = (ROOT / name).read_text(encoding="utf-8")[:600]
    assert f"]({other})" in head
