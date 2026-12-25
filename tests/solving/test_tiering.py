"""细档标度：冻结基线，不随当前动作图的入口成本移动。"""

from __future__ import annotations

import pytest

from bingo_grading import tiering, units


def _gate_actionset(nether: float = 10.0, the_end: float = 20.0):
    from bingo_grading.plan import Action, ActionSet, Requirement

    return ActionSet(
        label="gates",
        actions=(
            Action(
                action_id="portal:nether_gate",
                item=tiering.NETHER_ACCESS,
                cost=nether,
                yields={tiering.NETHER_ACCESS: 1.0},
            ),
            Action(
                action_id="portal:end_gate",
                item=tiering.THE_END_ACCESS,
                cost=the_end,
                yields={tiering.THE_END_ACCESS: 1.0},
                requires=(Requirement(tiering.NETHER_ACCESS, 1.0),),
            ),
        ),
    )


def test_scale_for_graph_uses_frozen_baseline() -> None:
    """入口成本变了，档位边界也不动（否则降难度时物品档位跟着缩）。"""
    scale = tiering.scale_for_graph(_gate_actionset(10.0, 20.0))
    assert scale.reference == pytest.approx(units.OVERWORLD_TIER_REFERENCE)
    assert scale.overworld_tiers == units.OVERWORLD_TIER_COUNT
    changed = tiering.scale_for_graph(_gate_actionset(12.0, 20.0))
    assert changed == scale


def test_scale_for_graph_returns_baseline_even_without_gates() -> None:
    from bingo_grading.plan import Action, ActionSet

    aset = ActionSet(
        "plain",
        (Action("get", "minecraft:stone", 1.0, {"minecraft:stone": 1.0}),),
    )
    assert tiering.scale_for_graph(aset) == units.baseline_tier_scale()


def test_scale_from_curves_also_returns_baseline() -> None:
    assert tiering.scale_from_curves() == units.baseline_tier_scale()
