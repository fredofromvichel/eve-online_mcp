from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import respx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from eve_mcp.services import Services
from eve_mcp.skills import RANK_ATTR, format_duration, sp_for_level
from tests.toolkit import CID, call, esi_get

EFT = (Path(__file__).parent / "fixtures" / "thorax_blaster.eft").read_text(encoding="utf-8")
GUNNERY, MEDIUM_HYBRID_TURRET = 3300, 3304
ATTRIBUTES = {"charisma": 19, "intelligence": 20, "memory": 20, "perception": 20, "willpower": 20}


def all_skill_ids(svc: Services) -> list[int]:
    """Alle Skills des SDE-Testauszugs (Kategorie 16)."""
    ids = [int(r["type_id"]) for r in svc.db.query("SELECT type_id FROM sde_types")]
    return [t.type_id for t in svc.sde.get_types(ids).values() if t.category_id == 16]


def mock_character(router: respx.MockRouter, skill_ids: list[int]) -> None:
    skills = [
        {"skill_id": i, "trained_skill_level": 5, "active_skill_level": 5, "skillpoints_in_skill": 256000 * 5}
        for i in skill_ids
    ]
    esi_get(router, f"/characters/{CID}/skills", {"skills": skills, "total_sp": 256000 * 5 * len(skills)})
    esi_get(router, f"/characters/{CID}/attributes", ATTRIBUTES)


async def test_check_fit_flyable(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    mock_character(router, all_skill_ids(svc))
    result = await call(server, "check_fit", eft=EFT)
    assert result["ship"] == "Thorax"
    assert result["fit_name"] == "Testfit Blaster"
    assert result["flyable"] is True
    assert result["missing_skills"] == []
    assert result["unresolved"] == []
    assert result["total_training_time"] == "<1m"
    assert any("Omega" in hint for hint in result["hinweise"])


async def test_check_fit_missing_with_chain_and_time(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    skills = [i for i in all_skill_ids(svc) if i not in (GUNNERY, MEDIUM_HYBRID_TURRET)]
    mock_character(router, skills)
    result = await call(server, "check_fit", eft=EFT)
    assert result["flyable"] is False
    missing = {m["skill"]: m for m in result["missing_skills"]}
    assert set(missing) == {"Gunnery", "Medium Hybrid Turret"}
    turret = missing["Medium Hybrid Turret"]
    assert turret["required_level"] == 1
    assert turret["current_level"] == 0
    assert "Heavy Ion Blaster I" in turret["required_by"]
    assert missing["Gunnery"]["required_level"] == 3
    assert "Medium Hybrid Turret" in missing["Gunnery"]["required_by"]
    order = result["training_order"]
    assert order.index("Gunnery") < order.index("Medium Hybrid Turret")
    total = 0
    for skill_id, name in ((GUNNERY, "Gunnery"), (MEDIUM_HYBRID_TURRET, "Medium Hybrid Turret")):
        rank = svc.sde.type_attributes(skill_id)[RANK_ATTR]
        sp = sp_for_level(rank, missing[name]["required_level"])
        seconds = round(sp / (20 + 20 / 2) * 60)  # perception 20 + willpower 20 / 2
        total += seconds
        assert missing[name]["sp_needed"] == sp
        assert missing[name]["training_time"] == format_duration(seconds)
    assert result["total_training_time"] == format_duration(total)


async def test_check_fit_unresolved_names_reported(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    mock_character(router, all_skill_ids(svc))
    eft = EFT.replace("Damage Control I\n", "Damage Control I\nNonexistent Module II\n")
    result = await call(server, "check_fit", eft=eft)
    assert result["unresolved"] == ["Nonexistent Module II"]
    assert result["missing_skills"] == []
    assert result["flyable"] is False
    assert any("Nonexistent Module II" in hint for hint in result["hinweise"])


async def test_check_fit_cargo_ignored(server: MCPServer, svc: Services, router: respx.MockRouter) -> None:
    mock_character(router, all_skill_ids(svc))
    result = await call(server, "check_fit", eft=EFT + "Tritanium x500\n")
    assert "Antimatter Charge M" in result["cargo_ignored"]
    assert "Tritanium" in result["cargo_ignored"]
    assert "Hobgoblin I" not in result["cargo_ignored"]


async def test_check_fit_drone_requirements_checked(
    server: MCPServer, svc: Services, router: respx.MockRouter
) -> None:
    mock_character(router, [i for i in all_skill_ids(svc) if i != 24241])  # ohne Light Drone Operation
    result = await call(server, "check_fit", eft=EFT)
    missing = {m["skill"]: m for m in result["missing_skills"]}
    assert missing["Light Drone Operation"]["required_by"] == ["Hobgoblin I"]


async def test_check_fit_invalid_eft(server: MCPServer) -> None:
    with pytest.raises(ToolError, match="EFT"):
        await server.call_tool("check_fit", {"eft": "kein Fitting"})


async def test_type_info_ship(server: MCPServer) -> None:
    result = await call(server, "get_type_info", name_or_id="thorax")
    assert result["type_id"] == 627
    assert result["name"] == "Thorax"
    assert result["group"] == "Cruiser"
    assert result["category"] == "Ship"
    assert result["fitting"] == {"kind": "output", "powergrid": 860, "cpu": 330, "calibration": 400}
    assert result["slots"] == {
        "high": 5,
        "mid": 4,
        "low": 5,
        "rig": 3,
        "turret_hardpoints": 5,
        "launcher_hardpoints": 0,
    }
    assert {"skill": "Gallente Cruiser", "level": 1} in result["required_skills"]
    names = {a["name"] for a in result["attributes"]}
    assert "powerOutput" in names


async def test_type_info_module(server: MCPServer) -> None:
    result = await call(server, "get_type_info", name_or_id="Heavy Ion Blaster I")
    assert result["fitting"]["kind"] == "usage"
    assert result["fitting"]["powergrid"] > 0
    assert "slots" not in result
    pg: dict[str, Any] = next(a for a in result["attributes"] if a["name"] == "power")
    assert pg["unit"] == "MW"


async def test_type_info_by_id_and_unknown(server: MCPServer) -> None:
    assert (await call(server, "get_type_info", name_or_id="627"))["name"] == "Thorax"
    with pytest.raises(ToolError, match="Heavy Ion Blaster I"):
        await server.call_tool("get_type_info", {"name_or_id": "Heavy Ion"})
    with pytest.raises(ToolError, match="Keine Treffer"):
        await server.call_tool("get_type_info", {"name_or_id": "Gibtsnicht"})
