"""Parser für Fittings im EFT-Format (wie aus dem Spiel kopiert)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

_HEADER_RE = re.compile(r"^\[\s*([^,\]]+?)\s*(?:,\s*(.*?)\s*)?\]$")
_EMPTY_SLOT_RE = re.compile(r"^\[\s*empty\b.*\]$", re.IGNORECASE)
_OFFLINE_RE = re.compile(r"\s*/offline\s*$", re.IGNORECASE)
_QUANTITY_RE = re.compile(r"^(.+?)\s+x\s*(\d+)$", re.IGNORECASE)
_SPACES_RE = re.compile(r"\s+")


class EftParseError(ValueError):
    """Text ist kein gültiges EFT-Fitting."""


@dataclass(frozen=True)
class FitItem:
    name: str
    quantity: int
    section: Literal["module", "drone_or_cargo"]
    charge: str | None


@dataclass(frozen=True)
class Fit:
    ship: str
    name: str
    items: list[FitItem] = field(default_factory=list)


def _clean(line: str) -> str:
    return _SPACES_RE.sub(" ", line).strip()


def parse_eft(text: str) -> Fit:
    lines = [_clean(line) for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [line for line in lines if line]
    if not lines:
        raise EftParseError("Leeres Fitting: bitte EFT-Text aus dem Spiel einfügen.")
    header = _HEADER_RE.match(lines[0])
    if header is None:
        raise EftParseError(
            "Erste Zeile muss `[Schiffstyp, Fitname]` sein (EFT-Format, im Spiel über "
            "Fitting → Copy to Clipboard)."
        )
    ship, name = header.group(1), header.group(2) or ""
    items: list[FitItem] = []
    for line in lines[1:]:
        if _EMPTY_SLOT_RE.match(line) or line.startswith("["):
            continue
        line = _OFFLINE_RE.sub("", line)
        quantity = _QUANTITY_RE.match(line)
        if quantity:
            items.append(FitItem(quantity.group(1).strip(), int(quantity.group(2)), "drone_or_cargo", None))
            continue
        module, _, charge = line.partition(",")
        items.append(FitItem(module.strip(), 1, "module", charge.strip() or None))
    return Fit(ship=ship, name=name, items=items)
