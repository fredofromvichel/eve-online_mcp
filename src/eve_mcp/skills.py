"""Skillpunkte, Trainingszeiten und Skill-Voraussetzungen (Formeln wie im Spiel)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

# (requiredSkillN, requiredSkillNLevel) – Dogma-Attribut-IDs aus der SDE
REQUIRED_SKILL_ATTRS = ((182, 277), (183, 278), (184, 279), (1285, 1286), (1289, 1287), (1290, 1288))
RANK_ATTR = 275
PRIMARY_ATTR = 180
SECONDARY_ATTR = 181
ATTRIBUTE_NAMES = {164: "charisma", 165: "intelligence", 166: "memory", 167: "perception", 168: "willpower"}

AttrsOf = Callable[[int], Mapping[int, float]]


@dataclass(frozen=True)
class TrainedSkill:
    level: int
    skillpoints: int


@dataclass(frozen=True)
class MissingSkill:
    skill_id: int
    current_level: int
    required_level: int
    sp_needed: int
    seconds: int


def sp_for_level(rank: float, level: int) -> int:
    """Gesamt-SP, die ein Skill mit `rank` auf Stufe `level` hat."""
    if level <= 0:
        return 0
    # Rundung vor ceil gleicht Gleitkommafehler aus (sqrt(32)**2 == 32.000000000000004)
    return math.ceil(round(250 * rank * math.sqrt(32) ** (level - 1), 6))


def sp_per_minute(primary: float, secondary: float) -> float:
    """Trainingsgeschwindigkeit (Omega): Primärattribut + Sekundärattribut / 2."""
    return primary + secondary / 2


def direct_requirements(attrs: Mapping[int, float]) -> dict[int, int]:
    required: dict[int, int] = {}
    for skill_attr, level_attr in REQUIRED_SKILL_ATTRS:
        skill_id = int(attrs.get(skill_attr, 0))
        if skill_id <= 0:
            continue
        level = int(attrs.get(level_attr, 1))
        required[skill_id] = max(level, required.get(skill_id, 0))
    return required


def requirement_closure(roots: Mapping[int, int], attrs_of: AttrsOf) -> dict[int, int]:
    """Alle benötigten Skills inkl. Voraussetzungen; je Skill die höchste geforderte Stufe."""
    result: dict[int, int] = {}
    expanded: set[int] = set()
    stack = list(roots.items())
    while stack:
        skill_id, level = stack.pop()
        result[skill_id] = max(level, result.get(skill_id, 0))
        if skill_id in expanded:
            continue
        expanded.add(skill_id)
        stack.extend(direct_requirements(attrs_of(skill_id)).items())
    return result


def training_order(required: Mapping[int, int], attrs_of: AttrsOf) -> list[int]:
    """Skill-IDs so sortiert, dass Voraussetzungen vor den Skills stehen, die sie benötigen."""
    order: list[int] = []
    visited: set[int] = set()

    def visit(skill_id: int) -> None:
        if skill_id in visited:
            return
        visited.add(skill_id)
        for prerequisite in sorted(direct_requirements(attrs_of(skill_id))):
            if prerequisite in required:
                visit(prerequisite)
        order.append(skill_id)

    for skill_id in sorted(required):
        visit(skill_id)
    return order


def missing_skills(
    required: Mapping[int, int],
    trained: Mapping[int, TrainedSkill],
    attrs_of: AttrsOf,
    char_attributes: Mapping[str, int],
) -> list[MissingSkill]:
    """Skills unterhalb der geforderten Stufe mit fehlenden SP und Trainingszeit (Omega)."""
    result: list[MissingSkill] = []
    for skill_id in training_order(required, attrs_of):
        target = required[skill_id]
        have = trained.get(skill_id, TrainedSkill(0, 0))
        if have.level >= target:
            continue
        attrs = attrs_of(skill_id)
        sp_needed = max(0, sp_for_level(attrs.get(RANK_ATTR, 1), target) - have.skillpoints)
        primary = char_attributes.get(ATTRIBUTE_NAMES.get(int(attrs.get(PRIMARY_ATTR, 0)), ""), 17)
        secondary = char_attributes.get(ATTRIBUTE_NAMES.get(int(attrs.get(SECONDARY_ATTR, 0)), ""), 17)
        seconds = round(sp_needed / sp_per_minute(primary, secondary) * 60)
        result.append(MissingSkill(skill_id, have.level, target, sp_needed, seconds))
    return result


def format_duration(seconds: int) -> str:
    """Dauer als `"2d 3h 15m"`; unter einer Minute `"<1m"`."""
    if seconds < 60:
        return "<1m"
    minutes = seconds // 60
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    parts = [f"{value}{unit}" for value, unit in ((days, "d"), (hours, "h"), (minutes, "m")) if value]
    return " ".join(parts)
