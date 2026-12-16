from __future__ import annotations

from pathlib import Path

import pytest

from eve_mcp.eft import EftParseError, Fit, FitItem, parse_eft

FIXTURE = Path(__file__).parent / "fixtures" / "thorax_blaster.eft"


def thorax_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_parse_thorax() -> None:
    fit = parse_eft(thorax_text())
    assert fit.ship == "Thorax"
    assert fit.name == "Testfit Blaster"
    blasters = [i for i in fit.items if i.name == "Heavy Ion Blaster I"]
    assert len(blasters) == 5
    assert all(i.charge == "Antimatter Charge M" and i.section == "module" for i in blasters)
    assert FitItem("Hobgoblin I", 5, "drone_or_cargo", None) in fit.items
    assert FitItem("Antimatter Charge M", 1000, "drone_or_cargo", None) in fit.items
    assert not any("Empty" in i.name or "offline" in i.name.lower() for i in fit.items)
    assert not any(i.charge and "offline" in i.charge.lower() for i in fit.items)
    assert len(fit.items) == 14


def test_parse_eft_messy_input() -> None:
    messy = (
        "\r\n\r\n"
        + thorax_text()
        .replace("\n", "\r\n")
        .replace("Heavy Ion Blaster I, Antimatter", "Heavy\tIon Blaster I,\tAntimatter")
        .replace("/offline", "/OFFLINE")
        .replace("Hobgoblin I x5", "Hobgoblin I  x5 ")
        .replace("[Empty Low slot]", "[empty low slot]")
        .replace("[Thorax, Testfit Blaster]", "[Thorax,\tTestfit Blaster ]")
        + "\r\n\r\n  \r\n"
    )
    assert parse_eft(messy) == parse_eft(thorax_text())


def test_missing_header_raises() -> None:
    with pytest.raises(EftParseError):
        parse_eft("Damage Control I\nHobgoblin I x5")


def test_empty_text_raises() -> None:
    with pytest.raises(EftParseError):
        parse_eft("  \n\n ")


def test_header_without_name() -> None:
    fit = parse_eft("[Rifter]\nDamage Control I")
    assert fit == Fit("Rifter", "", [FitItem("Damage Control I", 1, "module", None)])
