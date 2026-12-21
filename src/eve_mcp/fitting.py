"""Baut aus einem EFT-Fitting den Inhalt für ESI `POST /characters/{id}/fittings`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from eve_mcp.eft import Fit
from eve_mcp.sde import Sde, SdeType

# Dogma-Effekte, die festlegen, in welchen Slot ein Modul gehört
EFFECT_SLOTS: dict[int, str] = {11: "low", 13: "med", 12: "high", 2663: "rig", 3772: "subsystem"}
SLOT_FLAGS: dict[str, str] = {
    "low": "LoSlot",
    "med": "MedSlot",
    "high": "HiSlot",
    "rig": "RigSlot",
    "subsystem": "SubSystemSlot",
}
# Höchstzahl der Flags, die ESI je Slotart kennt
FLAG_LIMITS: dict[str, int] = {"low": 8, "med": 8, "high": 8, "rig": 3, "subsystem": 4}

CATEGORY_SHIP = 6
CATEGORY_DRONE = 18
CATEGORY_FIGHTER = 87

ATTR_LOW_SLOTS = 12
ATTR_MED_SLOTS = 13
ATTR_HIGH_SLOTS = 14
ATTR_RIG_SLOTS = 1137
ATTR_MAX_SUBSYSTEMS = 1367
# Slot-Modifikatoren der Subsysteme von Strategic Cruisern (T3)
ATTR_HIGH_MODIFIER = 1374
ATTR_MED_MODIFIER = 1375
ATTR_LOW_MODIFIER = 1376

NAME_MAX = 50
DESCRIPTION_MAX = 500
DEFAULT_DESCRIPTION = "Angelegt über eve-mcp"


class FittingBuildError(Exception):
    """Fitting kann nicht angelegt werden; `code` ist maschinenlesbar."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class FittingItem:
    type_id: int
    flag: str
    quantity: int


@dataclass(frozen=True)
class BuiltFitting:
    ship_type_id: int
    ship_name: str
    name: str
    description: str
    items: list[FittingItem]
    slots: dict[str, dict[str, int]] = field(default_factory=dict)

    def esi_body(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "ship_type_id": self.ship_type_id,
            "items": [{"type_id": i.type_id, "flag": i.flag, "quantity": i.quantity} for i in self.items],
        }


def _slot_of(sde: Sde, item_type: SdeType) -> str | None:
    effects = sde.type_effects(item_type.type_id)
    for effect, slot in EFFECT_SLOTS.items():
        if effect in effects:
            return slot
    return None


def _bay_of(item_type: SdeType) -> str:
    if item_type.category_id == CATEGORY_DRONE:
        return "DroneBay"
    if item_type.category_id == CATEGORY_FIGHTER:
        return "FighterBay"
    return "Cargo"


def _capacity(sde: Sde, ship: SdeType, subsystems: list[SdeType]) -> dict[str, int]:
    attrs = sde.type_attributes(ship.type_id)
    sub_attrs = [sde.type_attributes(s.type_id) for s in subsystems]

    def total(base: int, modifier: int) -> int:
        return int(attrs.get(base, 0)) + sum(int(a.get(modifier, 0)) for a in sub_attrs)

    return {
        "low": total(ATTR_LOW_SLOTS, ATTR_LOW_MODIFIER),
        "med": total(ATTR_MED_SLOTS, ATTR_MED_MODIFIER),
        "high": total(ATTR_HIGH_SLOTS, ATTR_HIGH_MODIFIER),
        "rig": int(attrs.get(ATTR_RIG_SLOTS, 0)),
        "subsystem": min(int(attrs.get(ATTR_MAX_SUBSYSTEMS, 0)), FLAG_LIMITS["subsystem"]),
    }


def _check_texts(name: str, description: str) -> None:
    if not name or len(name) > NAME_MAX:
        raise FittingBuildError(
            "invalid_argument", f"Der Name muss 1–{NAME_MAX} Zeichen lang sein (ist {len(name)})."
        )
    if len(description) > DESCRIPTION_MAX:
        raise FittingBuildError(
            "invalid_argument",
            f"Die Beschreibung darf höchstens {DESCRIPTION_MAX} Zeichen haben (hat {len(description)}).",
        )


def build_fitting(
    fit: Fit, sde: Sde, *, name: str | None = None, description: str | None = None
) -> BuiltFitting:
    """Ordnet jedes Item einem ESI-Flag zu und prüft die Slots. Wirft `FittingBuildError`."""
    wanted = [fit.ship] + [i.name for i in fit.items] + [i.charge for i in fit.items if i.charge]
    found = sde.find_types(wanted)
    unresolved: list[str] = []
    for text in wanted:
        if text.lower() not in found and text not in unresolved:
            unresolved.append(text)
    ship = found.get(fit.ship.lower())
    if ship is not None and ship.category_id != CATEGORY_SHIP and fit.ship not in unresolved:
        unresolved.insert(0, fit.ship)
    if unresolved:
        raise FittingBuildError(
            "unresolved_items",
            "Unbekannte Namen (englische Spielnamen nötig), nichts gespeichert: " + ", ".join(unresolved),
            {"unresolved": unresolved},
        )
    assert ship is not None  # noqa: S101 - durch die Prüfung oben garantiert

    fit_name = (name if name is not None else fit.name).strip() or ship.name
    fit_description = DEFAULT_DESCRIPTION if description is None else description.strip()
    _check_texts(fit_name, fit_description)

    slotted: dict[str, list[SdeType]] = {slot: [] for slot in SLOT_FLAGS}
    bays: dict[tuple[int, str], int] = {}
    for entry in fit.items:
        item_type = found[entry.name.lower()]
        slot = _slot_of(sde, item_type) if entry.section == "module" else None
        if slot is not None:
            slotted[slot].append(item_type)
        else:
            key = (item_type.type_id, _bay_of(item_type))
            bays[key] = bays.get(key, 0) + entry.quantity
        if entry.charge:
            key = (found[entry.charge.lower()].type_id, "Cargo")
            bays[key] = bays.get(key, 0) + 1

    capacity = _capacity(sde, ship, slotted["subsystem"])
    slots = {
        slot: {"used": len(slotted[slot]), "available": min(capacity[slot], FLAG_LIMITS[slot])}
        for slot in SLOT_FLAGS
    }
    overfull = {slot: usage for slot, usage in slots.items() if usage["used"] > usage["available"]}
    if overfull:
        text = ", ".join(f"{slot}: {u['used']} von {u['available']}" for slot, u in overfull.items())
        raise FittingBuildError(
            "too_many_modules", f"Zu viele Module für {ship.name} ({text}); nichts gespeichert.", overfull
        )

    items = [
        FittingItem(item_type.type_id, f"{SLOT_FLAGS[slot]}{index}", 1)
        for slot in SLOT_FLAGS
        for index, item_type in enumerate(slotted[slot])
    ]
    items += [FittingItem(type_id, flag, quantity) for (type_id, flag), quantity in bays.items()]
    if not items:
        raise FittingBuildError("empty_fitting", "Das Fitting enthält keine Module oder Items.")
    return BuiltFitting(
        ship_type_id=ship.type_id,
        ship_name=ship.name,
        name=fit_name,
        description=fit_description,
        items=items,
        slots={slot: usage for slot, usage in slots.items() if usage["used"] or usage["available"]},
    )
