"""细档标度：主世界参考尺的冻结基线。

原先每次从当前动作图求解两道维度门的成本再生成 `TierScale`；但那样
「下界 / 末地成本下降」时档位边界会跟着一起缩，物品档位不降，看不出
降难度的效果。所以改用冻结的主世界参考尺（`units.OVERWORLD_TIER_REFERENCE`）：
主世界划 N 档，第 N 档之后按 ×2 自然延伸，下界 / 末地物品按成本落进 >N 档。

`gate_costs_from_curves` 仍返回**当前**动作图的入口成本（诊断与直方图的
门槛线用）。它只影响门槛标线，不影响档位边界。
"""

from __future__ import annotations

import math

from . import units
from .plan.actions import ActionSet
from .plan.whole import whole_choice

NETHER_ACCESS = "capability:nether_access"
THE_END_ACCESS = "capability:the_end_access"
GATES = (NETHER_ACCESS, THE_END_ACCESS)


def gate_costs_from_curves(
    actionset: ActionSet, curves: dict
) -> tuple[float, float] | None:
    """两道门的当前整次成本；缺任一道或不可行时返回 `None`。"""
    by_id = {action.action_id: action for action in actionset.actions}
    memo: dict = {}
    costs: list[float] = []
    for gate in GATES:
        choice = whole_choice(
            actionset, curves, gate, 1.0, memo=memo, actions_by_id=by_id
        )
        cost = choice.cost
        if cost is None or not math.isfinite(cost) or cost <= 0:
            return None
        costs.append(float(cost))
    return costs[0], costs[1]


def scale_from_curves(
    actionset: ActionSet | None = None, curves: dict | None = None
) -> units.TierScale:
    """细档表 = 主世界参考尺冻结基线，不依赖当前入口成本。"""
    return units.baseline_tier_scale()


def scale_for_graph(
    actionset: ActionSet | None = None, solved=None
) -> units.TierScale:
    """兼容旧调用方的入口（旧版从图上求门锚点），现在同样返回冻结基线。"""
    return units.baseline_tier_scale()
