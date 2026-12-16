"""Sicherheitsstatus von Sonnensystemen wie im Spiel angezeigt."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal


def display_security(sec: float) -> float:
    """Wert wie in der Spieloberfläche: eine Nachkommastelle, 0 < sec < 0.05 wird als 0.1 gezeigt."""
    if 0 < sec < 0.05:
        return 0.1
    return float(Decimal(str(sec)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def security_class(sec: float) -> Literal["highsec", "lowsec", "nullsec"]:
    shown = display_security(sec)
    if shown >= 0.5:
        return "highsec"
    if shown > 0.0:
        return "lowsec"
    return "nullsec"
