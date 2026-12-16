from __future__ import annotations

from collections.abc import Mapping

from eve_mcp.skills import (
    MissingSkill,
    TrainedSkill,
    direct_requirements,
    format_duration,
    missing_skills,
    requirement_closure,
    sp_for_level,
    sp_per_minute,
    training_order,
)

# Erfundene Skill-IDs; Attribute wie in der SDE (182/277 = requiredSkill1/-Level usw.)
SKILL_A, SKILL_B, SKILL_C, MODULE = 1, 2, 3, 100
ATTRS: dict[int, dict[int, float]] = {
    SKILL_A: {275: 1, 180: 165, 181: 166, 182: SKILL_B, 277: 3},
    SKILL_B: {275: 2, 180: 165, 181: 166, 182: SKILL_C, 277: 2},
    SKILL_C: {275: 1, 180: 167, 181: 168},
    MODULE: {182: SKILL_A, 277: 1, 183: SKILL_B, 278: 4},
}
CHAR_ATTRS = {"intelligence": 27, "memory": 21, "perception": 20, "willpower": 20, "charisma": 19}


def attrs_of(type_id: int) -> Mapping[int, float]:
    return ATTRS.get(type_id, {})


def test_sp_table_rank1() -> None:
    assert [sp_for_level(1, level) for level in range(1, 6)] == [250, 1415, 8000, 45255, 256000]
    assert sp_for_level(1, 0) == 0


def test_sp_rank5_level5() -> None:
    assert sp_for_level(5, 5) == 1280000


def test_sp_per_minute() -> None:
    assert sp_per_minute(27, 21) == 37.5


def test_direct_requirements() -> None:
    assert direct_requirements({182: 3300, 277: 3, 183: 3436, 278: 1}) == {3300: 3, 3436: 1}


def test_closure_takes_max_and_recurses() -> None:
    closure = requirement_closure(direct_requirements(ATTRS[MODULE]), attrs_of)
    assert closure == {SKILL_A: 1, SKILL_B: 4, SKILL_C: 2}


def test_closure_survives_cycle() -> None:
    cyclic = {SKILL_A: {182: SKILL_B, 277: 1}, SKILL_B: {182: SKILL_A, 277: 1}}
    assert requirement_closure({SKILL_A: 2}, lambda t: cyclic.get(t, {})) == {SKILL_A: 2, SKILL_B: 1}


def test_training_order_prerequisites_first() -> None:
    order = training_order({SKILL_A: 1, SKILL_B: 4, SKILL_C: 2}, attrs_of)
    assert order.index(SKILL_C) < order.index(SKILL_B) < order.index(SKILL_A)


def test_missing_skills_with_partial_sp() -> None:
    trained = {SKILL_B: TrainedSkill(level=2, skillpoints=3000), SKILL_C: TrainedSkill(5, 256000)}
    result = missing_skills({SKILL_B: 3, SKILL_C: 2}, trained, attrs_of, CHAR_ATTRS)
    assert result == [
        MissingSkill(
            skill_id=SKILL_B,
            current_level=2,
            required_level=3,
            sp_needed=16000 - 3000,
            seconds=round(13000 / 37.5 * 60),
        )
    ]


def test_untrained_skill_needs_full_sp() -> None:
    result = missing_skills({SKILL_C: 2}, {}, attrs_of, CHAR_ATTRS)
    assert result[0].current_level == 0
    assert result[0].sp_needed == 1415
    assert result[0].seconds == round(1415 / 30 * 60)  # perception 20 + willpower 20 / 2


def test_already_trained_not_missing() -> None:
    trained = {SKILL_A: TrainedSkill(level=3, skillpoints=8000)}
    assert missing_skills({SKILL_A: 3}, trained, attrs_of, CHAR_ATTRS) == []


def test_format_duration() -> None:
    assert format_duration(93_900) == "1d 2h 5m"
    assert format_duration(30) == "<1m"
    assert format_duration(3600) == "1h"
    assert format_duration(0) == "<1m"
