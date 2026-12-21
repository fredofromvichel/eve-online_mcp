from __future__ import annotations

from pathlib import Path

import pytest

from eve_mcp.db import Database
from eve_mcp.eft import parse_eft
from eve_mcp.fitting import FittingBuildError, build_fitting
from eve_mcp.sde import Sde, ensure_schema
from tests.sde_helpers import load_fixture_sde

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def sde(tmp_path: Path) -> Sde:
    db = Database(tmp_path / "sde.sqlite3")
    ensure_schema(db)
    load_fixture_sde(db)
    return Sde(db)


def _items(built: object) -> list[tuple[int, str, int]]:
    return [(i.type_id, i.flag, i.quantity) for i in built.items]  # type: ignore[attr-defined]


def test_thorax_flags(sde: Sde) -> None:
    built = build_fitting(parse_eft((FIXTURES / "thorax_blaster.eft").read_text()), sde)
    assert built.ship_type_id == 627
    assert built.name == "Testfit Blaster"
    items = _items(built)
    assert (9944, "LoSlot0", 1) in items
    assert (2046, "LoSlot1", 1) in items
    assert (3528, "LoSlot2", 1) in items
    assert (12052, "MedSlot0", 1) in items
    assert [i for i in items if i[0] == 569] == [(569, f"HiSlot{n}", 1) for n in range(5)]
    assert (31047, "RigSlot0", 1) in items
    assert (2454, "DroneBay", 5) in items
    # geladene Munition (5 Blaster) und Munition im Frachtraum landen zusammen im Cargo
    assert (230, "Cargo", 1005) in items


def test_vexor_drones_and_cargo(sde: Sde) -> None:
    built = build_fitting(parse_eft((FIXTURES / "vexor_drones.eft").read_text()), sde)
    items = _items(built)
    assert built.ship_type_id == 626
    assert [i[1] for i in items if i[1].startswith("LoSlot")] == [f"LoSlot{n}" for n in range(5)]
    assert [i[1] for i in items if i[1].startswith("MedSlot")] == [f"MedSlot{n}" for n in range(4)]
    assert (23527, "HiSlot3", 1) in items  # Drone Link Augmentor nach den Blastern
    assert [i[1] for i in items if i[1].startswith("RigSlot")] == ["RigSlot0", "RigSlot1", "RigSlot2"]
    assert (2183, "DroneBay", 5) in items
    assert (2454, "DroneBay", 5) in items
    assert (230, "Cargo", 503) in items
    assert (28668, "Cargo", 50) in items
    assert built.slots["low"] == {"used": 5, "available": 5}


def test_too_many_low_modules(sde: Sde) -> None:
    eft = "[Vexor, Zu viel]\n" + "Damage Control I\n" * 6
    with pytest.raises(FittingBuildError) as err:
        build_fitting(parse_eft(eft), sde)
    assert err.value.code == "too_many_modules"
    assert err.value.details["low"] == {"used": 6, "available": 5}


def test_unknown_module_is_reported_with_all_lines(sde: Sde) -> None:
    eft = "[Vexor, Kaputt]\nDamage Control I\nGibts Nicht I\nHobgoblin I x5\nAuch Unbekannt x3"
    with pytest.raises(FittingBuildError) as err:
        build_fitting(parse_eft(eft), sde)
    assert err.value.code == "unresolved_items"
    assert err.value.details["unresolved"] == ["Gibts Nicht I", "Auch Unbekannt"]


def test_unknown_ship(sde: Sde) -> None:
    with pytest.raises(FittingBuildError) as err:
        build_fitting(parse_eft("[Tritanium, X]\nDamage Control I"), sde)
    assert err.value.code == "unresolved_items"
    assert err.value.details["unresolved"] == ["Tritanium"]


def test_t3_slots_come_from_subsystems(sde: Sde) -> None:
    eft = """[Proteus, T3]
Damage Control I
Damage Control I
Damage Control I
Damage Control I
Damage Control I

Heavy Ion Blaster I
Heavy Ion Blaster I
Heavy Ion Blaster I
Heavy Ion Blaster I
Heavy Ion Blaster I
Heavy Ion Blaster I

Proteus Core - Augmented Fusion Reactor
Proteus Defensive - Nanobot Injector
Proteus Offensive - Drone Synthesis Projector
Proteus Propulsion - Localized Injectors
"""
    built = build_fitting(parse_eft(eft), sde)
    items = _items(built)
    assert [i[1] for i in items if i[1].startswith("SubSystemSlot")] == [
        f"SubSystemSlot{n}" for n in range(4)
    ]
    assert built.slots["high"] == {"used": 6, "available": 6}
    assert built.slots["low"] == {"used": 5, "available": 5}
    with pytest.raises(FittingBuildError) as err:
        build_fitting(parse_eft(eft.replace("Proteus Core - Augmented Fusion Reactor\n", "")), sde)
    assert err.value.code == "too_many_modules"
    assert err.value.details["low"] == {"used": 5, "available": 3}


def test_name_override_and_limits(sde: Sde) -> None:
    fit = parse_eft("[Vexor, Alt]\nDamage Control I")
    assert build_fitting(fit, sde, name="Neu").name == "Neu"
    with pytest.raises(FittingBuildError) as err:
        build_fitting(fit, sde, name="x" * 51)
    assert err.value.code == "invalid_argument"
    with pytest.raises(FittingBuildError):
        build_fitting(fit, sde, description="x" * 501)
    assert build_fitting(parse_eft("[Vexor, ]\nDamage Control I"), sde).name == "Vexor"


def test_hull_only_fit_is_rejected(sde: Sde) -> None:
    with pytest.raises(FittingBuildError) as err:
        build_fitting(parse_eft("[Vexor, Leer]\n[Empty Low slot]"), sde)
    assert err.value.code == "empty_fitting"


def test_esi_body(sde: Sde) -> None:
    built = build_fitting(parse_eft("[Vexor, Body]\nDamage Control I\nHobgoblin I x2"), sde, description="d")
    assert built.esi_body() == {
        "name": "Body",
        "description": "d",
        "ship_type_id": 626,
        "items": [
            {"type_id": 2046, "flag": "LoSlot0", "quantity": 1},
            {"type_id": 2454, "flag": "DroneBay", "quantity": 2},
        ],
    }
