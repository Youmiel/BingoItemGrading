"""供给曲线的边界与非法输入：变异测试暴露出的断言缺口（2026-12-13）。

`tests/solving/test_plan_engine.py` 覆盖的是「规则」（排序、方差、组合），
这里补「边界」——零需求、容量上限、非法参数、空输入。这些分支在
`mutmut` 下大量存活，说明此前没有断言真正检查它们。

每一条对应一类曾经存活下来的变异；具体变异见 `docs/planning/todo.md` §5.1。
"""

from __future__ import annotations

import math

import pytest

from bingo_grading.plan import (
    Action,
    Curve,
    Requirement,
    Segment,
    SupplyError,
    merge_race,
    prune,
)
from bingo_grading.plan.supply import invocations_for, merge_fixed


# ---------------------------------------------------------------- 零需求


def test_zero_demand_costs_nothing() -> None:
    """取 0 件必须花 0，而不是某一段的单价。

    变异把 `cost(0)` 的返回值改成 1.0 曾存活——说明没人断言过这件事。
    """
    curve = Curve.of([Segment("a", 5.0, 10.0)])
    assert curve.cost(0) == 0.0
    assert curve.marginal_cost(0) == 0.0
    assert curve.fixed_cost(0) == 0.0
    assert curve.variance(0) == 0.0
    assert curve.covering(0) == ()


def test_negative_demand_also_costs_nothing() -> None:
    """负数件数按 0 处理（`<= EPS`），不能返回负成本。"""
    curve = Curve.of([Segment("a", 5.0, 10.0)])
    assert curve.cost(-1.0) == 0.0


def test_invocations_for_empty_demand_is_zero() -> None:
    action = Action("box", "a", 2.0, {"a": 2.0})
    assert invocations_for(action, {}) == 0.0


def test_invocations_for_zero_amount_is_zero() -> None:
    """需求里写了 0 件等于没需求，不能返回 inf。"""
    action = Action("box", "a", 2.0, {"a": 2.0})
    assert invocations_for(action, {"a": 0.0}) == 0.0


def test_invocations_for_unproduced_item_is_infinite() -> None:
    action = Action("box", "a", 2.0, {"a": 2.0})
    assert invocations_for(action, {"b": 1.0}) == math.inf


# ---------------------------------------------------------------- 容量上限


def test_cost_beyond_capacity_is_infinite() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    assert curve.cost(3) == pytest.approx(6.0)
    assert curve.cost(4) == math.inf
    assert curve.marginal_cost(4) == math.inf


def test_variance_beyond_capacity_is_infinite() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0, cv=0.5)])
    assert math.isinf(curve.variance(4))


def test_covering_returns_the_segments_used() -> None:
    """`covering(n)` 用的段集合与 `cost(n)` 是同一组（同一套最优选择）。"""
    curve = Curve.of([Segment("a", 2.0, 3.0), Segment("b", 5.0, 10.0)])
    assert [seg.action_id for seg in curve.covering(5.0)] == ["a", "b"]


# ---------------------------------------------------------------- 位置查询


def test_unit_cost_at_rejects_non_positive_position() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    with pytest.raises(SupplyError, match="件数必须为正"):
        curve.unit_cost_at(0.0)
    with pytest.raises(SupplyError, match="件数必须为正"):
        curve.unit_cost_at(-1.0)


def test_unit_cost_at_rejects_position_beyond_capacity() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    assert curve.unit_cost_at(3) == 2.0
    with pytest.raises(SupplyError, match="覆盖"):
        curve.unit_cost_at(4)


def test_segment_at_rejects_non_positive_position() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    with pytest.raises(SupplyError, match="件数必须为正"):
        curve.segment_at(0.0)


def test_segment_at_rejects_position_beyond_capacity() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    with pytest.raises(SupplyError, match="覆盖"):
        curve.segment_at(4)


# ---------------------------------------------------------------- 串联变换


def test_compose_rejects_non_positive_ratio() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    with pytest.raises(SupplyError, match="产量必须为正"):
        curve.compose(ratio=0.0)
    with pytest.raises(SupplyError, match="产量必须为正"):
        curve.compose(ratio=-1.0)


def test_compose_rejects_negative_fixed() -> None:
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    with pytest.raises(SupplyError, match="固定成本不能为负"):
        curve.compose(fixed=-0.1)


def test_compose_with_zero_fixed_keeps_unit_cost_over_ratio() -> None:
    """`fixed=0` 时单价就是 `父单价 / ratio`，不能把 ratio 漏掉。"""
    curve = Curve.of([Segment("a", 6.0, 10.0)])
    assert curve.compose(ratio=3.0).segments[0].unit_cost == pytest.approx(2.0)


def test_compose_does_not_scale_the_segment_fixed_cost() -> None:
    """段自带的固定成本（`once` 前置）做一次配方只付一次，不随产量放大。"""
    curve = Curve.of([Segment("a", 6.0, 10.0, fixed=(("capability:portal", 2.0),))])
    child = curve.compose(ratio=2.0)
    assert child.segments[0].fixed == (("capability:portal", 2.0),)


# ---------------------------------------------------------------- 段校验


def test_segment_rejects_negative_unit_cost() -> None:
    with pytest.raises(SupplyError, match="单价不能为负"):
        Segment("a", -1.0, 1.0)


def test_segment_rejects_negative_start() -> None:
    with pytest.raises(SupplyError, match="段起点不能为负"):
        Segment("a", 1.0, 1.0, start=-1.0)


def test_segment_rejects_non_finite_cv() -> None:
    with pytest.raises(SupplyError, match="相对标准差"):
        Segment("a", 1.0, 1.0, cv=math.inf)


def test_segment_rejects_negative_fixed_amount() -> None:
    with pytest.raises(SupplyError, match="固定成本不能为负"):
        Segment("a", 1.0, 1.0, fixed=(("capability:x", -1.0),))


# ---------------------------------------------------------------- 固定成本去重


def test_merge_fixed_keeps_the_larger_amount_per_name() -> None:
    """同名固定成本只付一次，取较大的那笔（保守）。"""
    merged = merge_fixed(
        [("capability:village", 2.0), ("capability:portal", 1.0)],
        [("capability:village", 3.0)],
    )
    assert dict(merged) == {"capability:village": 3.0, "capability:portal": 1.0}


def test_merge_fixed_single_group_is_passed_through() -> None:
    group = [("capability:village", 2.0)]
    assert merge_fixed(group) == (("capability:village", 2.0),)


def test_merge_fixed_output_is_sorted_by_name() -> None:
    """合并多组时按名字排序（单组走透传分支，不排序）。"""
    merged = merge_fixed([("b", 1.0)], [("a", 2.0)])
    assert [name for name, _ in merged] == ["a", "b"]


# ---------------------------------------------------------------- 并行来源


def test_merge_race_rejects_empty_input() -> None:
    with pytest.raises(SupplyError, match="不能为空"):
        merge_race([])


def test_merge_race_rejects_zero_cost_member() -> None:
    """零成本成员的速率无限，无法按速率分摊件数。"""
    with pytest.raises(SupplyError, match="零成本"):
        merge_race([Segment("a", 0.0, 5.0), Segment("b", 10.0, 5.0)])


def test_merge_race_single_member_keeps_its_cost() -> None:
    """只有一条来源时，并行合成等于它自己（速率不变）。"""
    merged = merge_race([Segment("a", 4.0, 5.0)])
    assert merged.unit_cost == pytest.approx(4.0)
    assert merged.capacity == pytest.approx(5.0)


def test_merge_race_sums_capacity() -> None:
    merged = merge_race([Segment("a", 10.0, 3.0), Segment("b", 20.0, 7.0)])
    assert merged.capacity == pytest.approx(10.0)


def test_merge_race_takes_the_earliest_level() -> None:
    """并行合成后的层号取最早能拿到的那个，便于排序。"""
    merged = merge_race(
        [Segment("a", 10.0, 3.0, level=2), Segment("b", 20.0, 7.0, level=1)]
    )
    assert merged.level == 1


# ---------------------------------------------------------------- 跳过便宜段


def test_covering_can_skip_the_cheapest_segment() -> None:
    """`skip=1` 丢掉最便宜的那段，只从后面的段里选。

    这是 `solve` 判断「最便宜的那段因为固定成本整体上并不便宜」时用的路径
    （`solve.py` 对 `range(len(segments))` 逐个 skip 试全价），此前没有直接测试。
    """
    curve = Curve.of([Segment("cheap", 1.0, 5.0), Segment("dear", 9.0, 10.0)])
    assert [seg.action_id for seg in curve.covering(3.0)] == ["cheap"]
    assert [seg.action_id for seg in curve.covering(3.0, skip=1)] == ["dear"]


def test_cost_with_skip_ignores_the_skipped_segment() -> None:
    curve = Curve.of([Segment("cheap", 1.0, 5.0), Segment("dear", 9.0, 10.0)])
    assert curve.cost(3.0) == pytest.approx(3.0)
    # skip=1 后只剩 dear，3 件要 27
    assert curve.covering(3.0, skip=1)[0].unit_cost == 9.0


def test_skip_past_the_last_segment_has_no_capacity() -> None:
    curve = Curve.of([Segment("a", 1.0, 5.0), Segment("b", 2.0, 5.0)])
    assert curve.covering(1.0, skip=2) == ()
    assert curve.cost(1.0) == pytest.approx(1.0), "skip 只影响本次查询，不改曲线"


def test_skip_does_not_change_the_curve_itself() -> None:
    """`skip` 是查询参数：同一曲线连续查两次，结果互不影响。"""
    curve = Curve.of([Segment("a", 1.0, 5.0), Segment("b", 2.0, 5.0)])
    curve.covering(6.0, skip=1)
    assert curve.cost(6.0) == pytest.approx(5.0 + 2.0)
    assert curve.total_capacity == pytest.approx(10.0)


# ---------------------------------------------------------------- 段定位


def test_segment_at_maps_position_to_the_covering_segment() -> None:
    """第 n 件落在哪段，必须与 `covering(n)` 选的段一致。"""
    curve = Curve.of([Segment("a", 2.0, 3.0), Segment("b", 5.0, 10.0)])
    assert curve.segment_at(1).action_id == "a"
    assert curve.segment_at(3).action_id == "a"
    assert curve.segment_at(4).action_id == "b"


def test_segment_at_respects_the_covering_choice() -> None:
    """`segment_at` 与 `covering` 用同一套「按总价最优」的选段，不是按单价。"""
    curve = Curve.of([Segment("a", 2.0, 3.0), Segment("b", 5.0, 10.0)])
    assert [seg.action_id for seg in curve.covering(5.0)] == ["a", "b"]
    assert curve.segment_at(5).action_id == "b"


# ---------------------------------------------------------------- 成本拆分


def test_marginal_plus_fixed_equals_total() -> None:
    """`cost = marginal_cost + fixed_cost`：三者的拆分必须自洽。"""
    curve = Curve.of(
        [
            Segment("a", 2.0, 3.0, fixed=(("capability:village", 4.0),)),
            Segment("b", 5.0, 10.0, fixed=(("capability:village", 4.0),)),
        ]
    )
    for demand in (1.0, 3.0, 5.0):
        total = curve.cost(demand)
        assert curve.marginal_cost(demand) + curve.fixed_cost(demand) == pytest.approx(total)


def test_fixed_cost_is_not_charged_twice_across_segments() -> None:
    """两段共用同一笔 `capability:village`，只付一次。"""
    curve = Curve.of(
        [
            Segment("a", 2.0, 3.0, fixed=(("capability:village", 4.0),)),
            Segment("b", 5.0, 10.0, fixed=(("capability:village", 4.0),)),
        ]
    )
    assert curve.fixed_cost(5.0) == pytest.approx(4.0)


def test_fixed_cost_keeps_the_larger_of_two_amounts() -> None:
    """同名固定成本金额不同时取较大者（保守），不能相加。"""
    curve = Curve.of(
        [
            Segment("a", 2.0, 3.0, fixed=(("capability:village", 4.0),)),
            Segment("b", 5.0, 10.0, fixed=(("capability:village", 9.0),)),
        ]
    )
    assert curve.fixed_cost(5.0) == pytest.approx(9.0)


# ---------------------------------------------------------------- 剪枝


def _action(
    action_id: str,
    item: str,
    cost: float,
    *,
    capacity: float = math.inf,
    requires: tuple[Requirement, ...] = (),
) -> Action:
    return Action(
        action_id=action_id,
        item=item,
        cost=cost,
        yields={item: 1.0},
        capacity=capacity,
        requires=requires,
    )


def test_prune_keeps_a_single_action() -> None:
    only = _action("a", "x", 1.0)
    result = prune([only])
    assert [action.action_id for action in result.kept] == ["a"]
    assert result.dropped == ()


def test_prune_keeps_one_of_two_identical_sources() -> None:
    """完全相同的两条来源互相支配，按 `action_id` 字典序只留第一条。

    否则两条会互相把对方判掉，结果一条都不剩。
    """
    result = prune([_action("b", "x", 1.0), _action("a", "x", 1.0)])
    assert [action.action_id for action in result.kept] == ["a"]
    assert dict(result.dropped) == {"b": "a"}


def test_prune_never_drops_race_actions() -> None:
    """并行来源不参与剪枝：贵的那条仍在提供额外速率。"""
    race = Action(
        action_id="race[x]",
        item="x",
        cost=9.0,
        yields={"x": 1.0},
        race="trips",
    )
    cheap = _action("a", "x", 1.0)
    result = prune([cheap, race])
    assert sorted(action.action_id for action in result.kept) == ["a", "race[x]"]


def test_prune_does_not_compare_different_items() -> None:
    """支配关系只在同一物品内成立：更贵的 y 不能淘汰更便宜的 x。"""
    result = prune([_action("a", "x", 1.0), _action("b", "y", 99.0)])
    assert sorted(action.action_id for action in result.kept) == ["a", "b"]


def test_prune_drops_strictly_worse_capacity() -> None:
    """更贵、容量更小、前置不更少 → 出局。"""
    good = _action("good", "x", 4.0, capacity=10.0)
    bad = _action("bad", "x", 8.0, capacity=2.0)
    result = prune([good, bad])
    assert [action.action_id for action in result.kept] == ["good"]
    assert dict(result.dropped) == {"bad": "good"}


# ================================================================
# 以下由变异测试暴露（2026-12-13 第二轮）。每条对应一类曾存活的变异，
# 具体清单见 docs/planning/todo.md §5.1。
# ================================================================


# ---------------------------------------------------------------- 曲线构造


def test_curve_of_recomputes_starts_accumulatively() -> None:
    """段起点累加：第三段从「前两段容量之和」开始。

    `start += capacity` 写成 `start = capacity` 时，第二段恰好蒙对
    （起点等于第一段容量），只有第三段能测出来。
    """
    curve = Curve.of(
        [
            Segment("a", 1.0, 3.0),
            Segment("b", 2.0, 5.0),
            Segment("c", 3.0, 7.0),
        ]
    )
    assert [seg.start for seg in curve.segments] == pytest.approx([0.0, 3.0, 8.0])
    assert [seg.end for seg in curve.segments] == pytest.approx([3.0, 8.0, 15.0])


def test_curve_of_drops_zero_capacity_segments() -> None:
    """容量 ≤ EPS 的段被丢弃，否则起点错位、`covering` 会选中它。"""
    curve = Curve.of(
        [
            Segment("a", 1.0, 3.0),
            Segment("empty", 0.5, 1e-12),
            Segment("b", 2.0, 5.0),
        ]
    )
    assert [seg.action_id for seg in curve.segments] == ["a", "b"]
    assert [seg.start for seg in curve.segments] == pytest.approx([0.0, 3.0])


def test_curve_of_sorts_by_full_price_not_unit_cost() -> None:
    """排序键是「拿 1 件的全价」（固定 + 边际），不是边际单价。"""
    cheap_full = Segment("cheap", 10.0, 5.0)
    cheap_marginal = Segment("dear", 1.0, 5.0, fixed=(("cap", 12.0),))
    curve = Curve.of([cheap_marginal, cheap_full])
    assert [seg.action_id for seg in curve.segments] == ["cheap", "dear"]


# ---------------------------------------------------------------- 容量截断


def test_limited_truncates_the_last_segment() -> None:
    curve = Curve.of([Segment("a", 1.0, 5.0), Segment("b", 2.0, 10.0)])
    limited = curve.limited(7.0)
    assert [seg.action_id for seg in limited.segments] == ["a", "b"]
    assert [seg.capacity for seg in limited.segments] == pytest.approx([5.0, 2.0])
    assert limited.total_capacity == pytest.approx(7.0)


def test_limited_to_zero_or_less_is_empty() -> None:
    curve = Curve.of([Segment("a", 1.0, 5.0)])
    assert not curve.limited(0.0)
    assert not curve.limited(-1.0)


def test_limited_beyond_capacity_keeps_everything() -> None:
    curve = Curve.of([Segment("a", 1.0, 5.0)])
    assert curve.limited(100.0).total_capacity == pytest.approx(5.0)


# ---------------------------------------------------------------- 排除来源


def test_excluding_without_prefixes_returns_self() -> None:
    curve = Curve.of([Segment("loot:a", 1.0, 5.0)])
    assert curve.excluding() is curve


def test_excluding_drops_matching_segments_and_restarts() -> None:
    curve = Curve.of([Segment("loot:a", 1.0, 5.0), Segment("mine:b", 2.0, 10.0)])
    kept = curve.excluding("loot:")
    assert [seg.action_id for seg in kept.segments] == ["mine:b"]
    assert kept.segments[0].start == 0.0, "删段后起点要重算"


def test_excluding_keeps_curve_when_nothing_matches() -> None:
    curve = Curve.of([Segment("loot:a", 1.0, 5.0)])
    assert curve.excluding("trade:") is curve


def test_excluding_checks_race_members_too() -> None:
    """并行段的 `action_id` 是 `race[...]`，但成员里有原来源。"""
    race = merge_race([Segment("loot:a", 10.0, 5.0), Segment("mine:b", 20.0, 5.0)])
    curve = Curve.of([race])
    assert not curve.excluding("loot:").segments


# ---------------------------------------------------------------- 序列化


def test_segment_as_dict_uses_none_for_infinite_capacity() -> None:
    """无限容量序列化成 `None`（JSON 没有 inf）。"""
    data = Segment("a", 2.0, math.inf).as_dict()
    assert data["capacity"] is None
    assert data["end"] is None


def test_segment_as_dict_keeps_numeric_values_as_floats() -> None:
    """数值必须是 float，不能退化成 int（`round(x)` 会返回 int）。"""
    data = Segment("a", 2.5, 5.0).as_dict()
    assert data["unit_cost"] == 2.5
    assert isinstance(data["unit_cost"], float)
    assert data["capacity"] == 5.0
    assert isinstance(data["capacity"], float)
    assert data["start"] == 0.0
    assert isinstance(data["start"], float), "`round(0.0)` 会变 int 0"
    assert data["end"] == 5.0
    assert isinstance(data["end"], float)


def test_curve_as_dict_reports_none_for_infinite_total_capacity() -> None:
    """无限总容量也要序列化成 `None`，不能写成 `inf`。"""
    curve = Curve.of([Segment("a", 1.0, math.inf)])
    data = curve.as_dict()
    assert data["capacity"] is None
    assert data["breaks"] == [], "单段没有交叉点"


def test_curve_as_dict_keeps_capacity_as_float() -> None:
    curve = Curve.of([Segment("a", 1.0, 3.0)])
    assert isinstance(curve.as_dict()["capacity"], float)


def test_segment_as_dict_omits_optional_fields() -> None:
    """没有固定成本 / 成员 / cv / label 时这些键不出现。"""
    data = Segment("a", 2.0, 5.0).as_dict()
    assert set(data) == {
        "action_id",
        "unit_cost",
        "capacity",
        "start",
        "end",
        "level",
    }


def test_segment_as_dict_keeps_optional_fields_when_present() -> None:
    data = Segment(
        "a", 2.0, 5.0, fixed=(("cap", 3.0),), cv=0.25, label="x", level=2
    ).as_dict()
    assert data["fixed"] == {"cap": 3.0}
    assert data["fixed_cost"] == pytest.approx(3.0)
    assert data["cv"] == pytest.approx(0.25)
    assert data["label"] == "x"
    assert data["level"] == 2


def test_curve_as_dict_reports_breaks_and_segments() -> None:
    curve = Curve.of([Segment("a", 1.0, 3.0), Segment("b", 2.0, 5.0)])
    data = curve.as_dict()
    assert data["capacity"] == pytest.approx(8.0)
    assert data["breaks"] == pytest.approx([3.0])
    assert [seg["action_id"] for seg in data["segments"]] == ["a", "b"]


def test_pruned_as_dict_reports_kept_and_dropped() -> None:
    result = prune([_action("good", "x", 4.0, capacity=10.0), _action("bad", "x", 8.0, capacity=2.0)])
    data = result.as_dict()
    assert data["kept"] == ["good"]
    assert data["dropped"] == [{"action_id": "bad", "dominated_by": "good"}]


# ---------------------------------------------------------------- 并行合成细节


def test_merge_race_unit_cost_is_the_harmonic_combination() -> None:
    """速率相加：10 与 20 → `1/(1/10+1/20)` = 6.667。"""
    merged = merge_race([Segment("a", 10.0, 5.0), Segment("b", 20.0, 5.0)])
    assert merged.unit_cost == pytest.approx(1.0 / (1 / 10 + 1 / 20))


def test_merge_race_accepts_cheap_but_positive_members() -> None:
    """0.5 TU 的来源不是「零成本」，不能被拒（`<= 0` 写成 `<= 1` 会误杀）。"""
    merged = merge_race([Segment("a", 0.5, 5.0), Segment("b", 20.0, 5.0)])
    assert merged.unit_cost > 0


def test_merge_race_names_and_labels() -> None:
    merged = merge_race([Segment("b", 20.0, 5.0), Segment("a", 10.0, 5.0)])
    assert merged.action_id == "race[a|b]", "成员名按字典序拼"
    assert "a" in merged.label and "b" in merged.label


def test_merge_race_keeps_explicit_label() -> None:
    merged = merge_race([Segment("a", 10.0, 5.0)], label="自定义")
    assert merged.label == "自定义"


# ---------------------------------------------------------------- 固定成本合并


def test_merge_fixed_takes_max_when_amounts_decrease() -> None:
    """同名金额递减时取较大者，不能退成默认值。"""
    merged = merge_fixed([("cap", 5.0)], [("cap", 2.0)])
    assert dict(merged) == {"cap": 5.0}


def test_merge_fixed_keeps_amounts_below_one() -> None:
    """金额小于 1 时不能被默认值抬上去（`get(name, 1.0)` 会把 0.5 变成 1.0）。"""
    merged = merge_fixed([("cap", 0.5)], [("other", 2.0)])
    assert dict(merged) == {"cap": 0.5, "other": 2.0}


# ---------------------------------------------------------------- 支配关系边界


def test_dominates_requires_no_more_prerequisites() -> None:
    """前置更多的动作不支配前置更少的（哪怕更便宜）。"""
    from bingo_grading.plan.supply import _dominates

    better = _action("cheap", "x", 1.0, requires=(Requirement("tool", 1.0),))
    worse = _action("dear", "x", 2.0)
    assert not _dominates(better, worse)


def test_dominates_allows_equal_unit_cost() -> None:
    """单价相等不算「更贵」，仍可支配（条件是 `>` 不是 `>=`）。"""
    from bingo_grading.plan.supply import _dominates

    better = _action("a", "x", 1.0, capacity=10.0)
    worse = _action("b", "x", 1.0, capacity=10.0)
    assert _dominates(better, worse)


def test_dominates_requires_no_fewer_side_yields() -> None:
    """副产物更少的不支配（顺带拿到别的东西是好处）。"""
    from bingo_grading.plan.supply import _dominates

    better = Action("a", "x", 1.0, {"x": 1.0}, capacity=10.0)
    worse = Action("b", "x", 1.0, {"x": 1.0, "y": 1.0}, capacity=10.0)
    assert not _dominates(better, worse)


def test_dominates_requires_no_higher_overhead() -> None:
    """一次性成本更高的不支配。"""
    from bingo_grading.plan.supply import _dominates

    better = Action(
        "a", "x", 1.0, {"x": 1.0}, capacity=10.0, overhead=(("reach", 5.0),)
    )
    worse = Action("b", "x", 1.0, {"x": 1.0}, capacity=10.0)
    assert not _dominates(better, worse)


def test_discrete_action_does_not_dominate_divisible_one() -> None:
    """离散来源不能剪掉可分割来源：小需求量下后者只付一部分。

    反例：`kill:black_wool:sheep`（13.99/只，离散）曾把
    `mine:vein:black_wool`（16.68/块，可分割）剪掉，0.5 个羊毛因此按
    杀 1 只计价。这里用同形状的两条动作钉住规则。
    """
    from bingo_grading.plan.supply import _dominates

    kill = _action("kill:sheep", "x", 13.99)
    mine = _action("mine:vein:x", "x", 16.68)
    assert not _dominates(kill, mine)
    assert not _dominates(mine, kill)
    result = prune([kill, mine])
    assert sorted(a.action_id for a in result.kept) == ["kill:sheep", "mine:vein:x"]
    assert result.dropped == ()


def test_divisible_action_may_still_dominate_discrete_one() -> None:
    """可分割来源更便宜时仍可支配离散来源（规则只禁反方向）。"""
    from bingo_grading.plan.supply import _dominates

    cheap_mine = _action("mine:vein:x", "x", 5.0)
    dear_kill = _action("kill:sheep", "x", 13.99)
    assert _dominates(cheap_mine, dear_kill)
    result = prune([cheap_mine, dear_kill])
    assert [a.action_id for a in result.kept] == ["mine:vein:x"]
    assert dict(result.dropped) == {"kill:sheep": "mine:vein:x"}


# ---------------------------------------------------------------- 段校验


def test_segment_allows_zero_fixed_amount() -> None:
    """固定成本为 0 是合法的（不是负），不能拒绝。"""
    seg = Segment("a", 1.0, 1.0, fixed=(("cap", 0.0),))
    assert seg.fixed_cost == 0.0


# ---------------------------------------------------------------- 位置边界


def test_unit_cost_at_accepts_the_last_position() -> None:
    """位置恰好等于累计容量时仍落在最后一段（边界用 `<=`）。"""
    curve = Curve.of([Segment("a", 2.0, 3.0)])
    assert curve.unit_cost_at(3) == 2.0
    with pytest.raises(SupplyError):
        curve.unit_cost_at(3.0001)


def test_breaks_is_empty_for_a_single_segment() -> None:
    """只有一段时没有交叉点。"""
    assert Curve.of([Segment("a", 1.0, 5.0)]).breaks() == ()


# ---------------------------------------------------------------- 串联变换


def test_compose_with_defaults_is_identity() -> None:
    """`compose()` 无参数时不改单价与容量。"""
    curve = Curve.of([Segment("a", 6.0, 10.0)])
    same = curve.compose()
    assert same.segments[0].unit_cost == pytest.approx(6.0)
    assert same.segments[0].capacity == pytest.approx(10.0)


def test_compose_keeps_action_id_label_and_level() -> None:
    """串联后段的身份（id / label / level）要保留，否则报告里认不出来。"""
    curve = Curve.of([Segment("loot:x", 6.0, 10.0, label="跑一趟", level=3)])
    child = curve.compose(ratio=2.0)
    assert child.segments[0].action_id == "loot:x"
    assert child.segments[0].label == "跑一趟"
    assert child.segments[0].level == 3


# ---------------------------------------------------------------- 段定位多段


def test_segment_at_accumulates_across_three_segments() -> None:
    """三段时第三段的定位需要累加前两段容量（`total = capacity` 会错）。"""
    curve = Curve.of(
        [
            Segment("a", 1.0, 3.0),
            Segment("b", 2.0, 4.0),
            Segment("c", 3.0, 5.0),
        ]
    )
    assert curve.segment_at(2).action_id == "a"
    assert curve.segment_at(4).action_id == "b"
    assert curve.segment_at(9).action_id == "c"


def test_full_segments_keep_large_curve_prefix_tie_order() -> None:
    """大曲线先看全价前缀，末段 d 先于单段 c 胜出，差值在 EPS 内。"""
    curve = Curve((
        Segment("a", 3.0, 2.0),
        Segment("b", 1.0, 2.0, fixed=(("fee", 10.0),)),
        Segment("c", 2.0, 2.0, fixed=(("fee", 1.0),)),
        Segment("d", 0.0, 2.0, fixed=(("fee", 5.0 + 5e-10),)),
        *(Segment(str(i), 20.0, 2.0) for i in range(9)),
    ))
    assert curve.covering(2.0) == (curve.segments[3],)
    # 跳过第一段后进入小曲线分支，改为按掩码顺序先遇到 c。
    assert curve.covering(2.0, skip=1) == (curve.segments[2],)


def test_mixed_capacity_keeps_small_segments_and_shared_fees() -> None:
    curve = Curve.of([
        Segment("tiny", 0.5, 2, fixed=(("trip", 4.0),)),
        Segment("other", 1.0, math.inf, fixed=(("detour", 8.0),)),
        Segment("finish", 2.0, math.inf, fixed=(("trip", 4.0),)),
        Segment("direct", 3.0, math.inf),
    ])
    assert [s.action_id for s in curve.covering(4)] == ["tiny", "finish"]
    assert curve.cost(4) == 9.0
    assert curve.fixed_cost(4) == 4.0


def test_prune_uses_first_matching_race_member_across_interleaved_items() -> None:
    first = Action("a", "x", 1, {"x": 1}, race="search")
    other = Action("b", "y", 0, {"y": 1})
    faster = Action("c", "x", 0, {"x": 1})
    last = Action("d", "x", 3, {"x": 1})
    result = prune([last, faster, other, first])
    assert result.kept == (first, other, faster)
    assert result.dropped == (("d", "a"),)
