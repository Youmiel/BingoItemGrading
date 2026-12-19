"""整次调用口径：不可分割的动作至少做一次（`plan` 与 `grade` 共用）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from bingo_grading import grade
from bingo_grading.plan import (
    MODE_ONCE,
    MODE_PER_USE,
    Action,
    ActionSet,
    Curve,
    Requirement,
    Segment,
    solve,
)
from bingo_grading.plan.whole import _solve_choice, whole_choice, whole_choices
from bingo_grading.sources import actionsets


def _solved(actions, target: str = "minecraft:t", count: float = 1.0):
    actionset = ActionSet("whole", tuple(actions))
    return actionset, solve(actionset, target, count, prune_dominated=False)


def test_loot_trip_is_billed_once() -> None:
    """一整趟产出 5.53 件、成本 52.22：要 3 件也得付一整趟，不能按 0.54 趟算。"""
    actionset, solved = _solved(
        (
            Action(
                "make",
                "minecraft:t",
                1.0,
                {"minecraft:t": 1.0},
                requires=(Requirement("minecraft:p", 3.0, MODE_PER_USE),),
            ),
            Action("loot:trip", "minecraft:p", 52.22, {"minecraft:p": 5.53}),
        )
    )
    choice = whole_choice(actionset, solved.curves, "minecraft:t", 1.0, want_children=True)
    assert choice.cost == pytest.approx(1.0 + 52.22)
    child = choice.children[0]
    assert child.action_id == "loot:trip"
    assert child.calls == 1.0
    # 连续松弛仍是按件的（这就是两套口径的差别，图不再直接展示它）。
    assert solved.curve_of("minecraft:p").cost(3.0) == pytest.approx(52.22 * 3 / 5.53)


def test_divisible_action_still_prorates() -> None:
    """`craft:` 可分割：要 3 件就只付 3 件的钱。"""
    actionset, solved = _solved(
        (
            Action(
                "make",
                "minecraft:t",
                1.0,
                {"minecraft:t": 1.0},
                requires=(Requirement("minecraft:p", 3.0, MODE_PER_USE),),
            ),
            Action("craft:p", "minecraft:p", 52.22, {"minecraft:p": 5.53}),
        )
    )
    choice = whole_choice(actionset, solved.curves, "minecraft:t", 1.0, want_children=True)
    child = choice.children[0]
    assert child.calls == pytest.approx(3 / 5.53)
    assert choice.cost == pytest.approx(1.0 + 52.22 * 3 / 5.53)


def test_atomic_quantity_scales_with_calls() -> None:
    """前置要 2 趟就按 2 趟计：整次口径必须递归到原料层。"""
    actionset, solved = _solved(
        (
            Action(
                "make",
                "minecraft:t",
                1.0,
                {"minecraft:t": 1.0},
                requires=(Requirement("minecraft:p", 2.0, MODE_PER_USE),),
            ),
            Action("kill:p", "minecraft:p", 10.0, {"minecraft:p": 1.0}),
        )
    )
    choice = whole_choice(actionset, solved.curves, "minecraft:t", 1.0, want_children=True)
    child = choice.children[0]
    assert child.calls == 2.0
    assert choice.cost == pytest.approx(1.0 + 20.0)


def test_once_dedup_applies_without_asking_for_children() -> None:
    """`want_children=False` 也走去重：`bg grade` 只报一个数，口径必须和 `bg plan` 一致。

    反例：去重信息藏在树里，只有 `want_children=True` 才建树时，`bg grade` 会按
    「每处各付一遍」报数（`elytra` 实测 1762.91 vs 1530.61），同一件事两个答案。
    """
    once = Requirement("capability:site", 1.0, MODE_ONCE)
    actionset, solved = _solved(
        (
            Action(
                "make",
                "minecraft:t",
                1.0,
                {"minecraft:t": 1.0},
                requires=(
                    Requirement("minecraft:a", 1.0, MODE_PER_USE),
                    Requirement("minecraft:b", 1.0, MODE_PER_USE),
                ),
            ),
            Action(
                "craft:a",
                "minecraft:a",
                2.0,
                {"minecraft:a": 1.0},
                requires=(once,),
            ),
            Action(
                "craft:b",
                "minecraft:b",
                3.0,
                {"minecraft:b": 1.0},
                requires=(once,),
            ),
            Action("travel:site", "capability:site", 40.0, {"capability:site": 1.0}),
        )
    )
    bare = whole_choice(actionset, solved.curves, "minecraft:t", 1.0)
    tree = whole_choice(
        actionset, solved.curves, "minecraft:t", 1.0, want_children=True
    )
    # 同一趟站点只收一次：1 + 2 + 3 + 40
    assert bare.cost == pytest.approx(46.0)
    assert tree.cost == pytest.approx(46.0)
    # 不要树时不返回 children，成本照样是去重后的
    assert bare.children == ()


def test_whole_choices_lists_routes_by_excluding_previous_top() -> None:
    """第 2 条路线 = 排除第 1 条的顶层来源，前置各取自己的整次最优。"""
    actionset, solved = _solved(
        (
            Action("make", "minecraft:t", 1.0, {"minecraft:t": 1.0}),
            Action("loot:a", "minecraft:t", 10.0, {"minecraft:t": 1.0}),
            Action("loot:b", "minecraft:t", 30.0, {"minecraft:t": 1.0}),
        )
    )
    choices = whole_choices(actionset, solved.curves, "minecraft:t", 1.0, limit=3)
    assert [item.action_id for item in choices] == ["make", "loot:a", "loot:b"]
    assert [item.cost for item in choices] == pytest.approx([1.0, 10.0, 30.0])


def _memo_trap(*, reverse_requires: bool = False, reverse_actions: bool = False):
    """「先求 A 会缓存受限值、后求 B 需要无约束值」的最小图。

    `t` 要 1 个 `e`（per_use）和能力 `c`（once）。`e` 有两条来源：直接打 50，
    或者用 `c` 换（`c` 本身贵时不划算）。`c` 有两条来源：用 2 个 `e` 训练
    （1 + 2×50 = 101），或者慢慢磨 400。

    旧实现先解 `e`，在 `seen={t, e}` 下进入 `c`：训练路线回到 `e` 被剪掉，
    `c` 被缓存成 400；随后 `t` 自己要 `c` 时命中缓存，得到 1 + 50 + 400 = 451。
    正确答案是 1 + 50 + 101 = 152。
    """
    requires = (
        Requirement("minecraft:e", 1.0, MODE_PER_USE),
        Requirement("capability:c", 1.0, MODE_ONCE),
    )
    actions = [
        Action(
            "make",
            "minecraft:t",
            1.0,
            {"minecraft:t": 1.0},
            requires=tuple(reversed(requires)) if reverse_requires else requires,
        ),
        Action("loot:e", "minecraft:e", 50.0, {"minecraft:e": 1.0}),
        Action(
            "trade_e",
            "minecraft:e",
            0.0,
            {"minecraft:e": 1.0},
            requires=(Requirement("capability:c", 1.0, MODE_ONCE),),
        ),
        Action(
            "train_c",
            "capability:c",
            1.0,
            {"capability:c": 1.0},
            requires=(Requirement("minecraft:e", 2.0, MODE_PER_USE),),
        ),
        Action("grind_c", "capability:c", 400.0, {"capability:c": 1.0}),
    ]
    if reverse_actions:
        actions.reverse()
    return _solved(actions)


@pytest.mark.parametrize("reverse_requires", [False, True])
@pytest.mark.parametrize("reverse_actions", [False, True])
def test_result_does_not_depend_on_evaluation_order(
    reverse_requires: bool, reverse_actions: bool
) -> None:
    """调换前置顺序和动作排列，整次成本不变。"""
    actionset, solved = _memo_trap(
        reverse_requires=reverse_requires, reverse_actions=reverse_actions
    )
    choice = whole_choice(actionset, solved.curves, "minecraft:t", 1.0, want_children=True)
    assert choice.cost == pytest.approx(152.0)
    by_item = {child.item: child for child in choice.children}
    assert by_item["capability:c"].action_id == "train_c"
    assert by_item["minecraft:e"].action_id == "loot:e"


def test_shared_memo_is_order_independent() -> None:
    """同一份 `memo` 先问谁后问谁，答案都和各自单独求一样。"""
    actionset, solved = _memo_trap()
    items = [("minecraft:e", 1.0), ("capability:c", 1.0), ("minecraft:t", 1.0)]
    fresh = {
        name: whole_choice(actionset, solved.curves, name, need).cost
        for name, need in items
    }
    for order in (items, list(reversed(items))):
        memo: dict = {}
        shared = {
            name: whole_choice(actionset, solved.curves, name, need, memo=memo).cost
            for name, need in order
        }
        assert shared == pytest.approx(fresh)
    assert fresh["capability:c"] == pytest.approx(101.0)


def test_seen_bans_items_everywhere_and_exclude_only_the_top() -> None:
    """`seen` 是禁用物品集合（整棵树）；`exclude` 只排除根的顶层来源。"""
    actionset, solved = _memo_trap()
    banned = whole_choice(
        actionset,
        solved.curves,
        "capability:c",
        1.0,
        seen=frozenset({"minecraft:e"}),
    )
    assert banned.action_id == "grind_c"
    assert banned.cost == pytest.approx(400.0)
    cyclic = whole_choice(
        actionset, solved.curves, "minecraft:e", 1.0, seen=frozenset({"minecraft:e"})
    )
    assert cyclic.cost is None and cyclic.blocked == "cycle"
    other = whole_choice(
        actionset, solved.curves, "minecraft:e", 1.0, exclude=frozenset({"loot:e"})
    )
    # 只能用 `c` 换：`c` 内部仍可用 `loot:e`（exclude 不往下传）。
    assert other.action_id == "trade_e"
    assert other.cost == pytest.approx(101.0)


def test_unreachable_item_is_reported_missing() -> None:
    """只能靠自己（换个件数）才能得到的物品没有有限决策树，必须返回不可达而不是死循环。"""
    actionset, solved = _solved(
        (
            Action(
                "make",
                "minecraft:t",
                1.0,
                {"minecraft:t": 1.0},
                requires=(Requirement("minecraft:p", 1.0, MODE_PER_USE),),
            ),
            Action(
                "craft:p",
                "minecraft:p",
                1.0,
                {"minecraft:p": 1.0},
                requires=(Requirement("minecraft:q", 2.0, MODE_PER_USE),),
            ),
            Action(
                "craft:q",
                "minecraft:q",
                1.0,
                {"minecraft:q": 1.0},
                requires=(Requirement("minecraft:p", 2.0, MODE_PER_USE),),
            ),
        )
    )
    choice = whole_choice(actionset, solved.curves, "minecraft:t", 1.0)
    assert choice.cost is None
    assert choice.blocked == "missing"


def test_shared_memo_separates_seen_exclude_and_graph() -> None:
    aset, solved = _memo_trap()
    by_id = {action.action_id: action for action in aset.actions}
    memo = {}

    def price(**kwargs):
        return whole_choice(
            aset, solved.curves, "capability:c", 1, memo=memo, actions_by_id=by_id,
            **kwargs,
        )

    assert price(seen={"minecraft:e"}).cost == 400
    assert price().cost == 101
    assert price(exclude={"train_c"}).cost == 400
    assert price(seen={"minecraft:e"}, exclude={"grind_c"}).cost is None
    assert price(seen={"capability:c"}).blocked == "cycle"
    assert price(want_children=True).children[0].need == 2

    other, result = _solved(
        [Action("alternative", "capability:c", 7, {"capability:c": 1})],
        target="capability:c",
    )
    assert whole_choice(other, result.curves, "capability:c", 1, memo=memo).cost == 7


def test_batch_output_can_make_an_expensive_input_cheaper() -> None:
    """B 先找到 9 TU 的来源，随后用 100 TU 的 C 一次产出 100 个，每件只要 1 TU。"""
    aset, result = _solved([
        Action("buy", "minecraft:t", 6, {"minecraft:t": 1}),
        Action("via_b", "minecraft:t", 0, {"minecraft:t": 1},
               requires=(Requirement("b", 1, MODE_PER_USE),)),
        Action("direct", "b", 9, {"b": 1}),
        Action("bulk", "b", 0, {"b": 100},
               requires=(Requirement("c", 1, MODE_PER_USE),)),
        Action("input", "c", 100, {"c": 1}),
    ])
    c = _solve_choice(aset, result.curves, "minecraft:t", 1, want_children=True)
    assert c.cost == pytest.approx(1)
    assert c.children[0].action_id == "bulk"


def test_demand_is_not_rounded_before_discrete_calls() -> None:
    aset, result = _solved([Action("loot:t", "minecraft:t", 10, {"minecraft:t": 1})])
    memo = {}
    for demand, calls in ((1, 1), (1.0000001, 2), (1, 1)):
        c = whole_choice(aset, result.curves, "minecraft:t", demand, memo=memo)
        assert (c.need, c.calls, c.cost) == (demand, calls, calls * 10)


def test_zero_cost_cycle_keeps_a_finite_exit() -> None:
    """同价时不能把回到自己的候选当成可独立展开的最优前置。"""
    actions = (
        Action("a_loop", "t", 0, {"t": 1}, requires=(Requirement("b", 1, MODE_PER_USE),)),
        Action("b_loop", "b", 0, {"b": 1}, requires=(Requirement("t", 1, MODE_PER_USE),)),
        Action("z_exit", "t", 5, {"t": 1}),
    )
    # 手工给出完整曲线，避免上游求解器先一步剪掉环。
    aset = ActionSet("cycle", actions)
    curves = {
        name: Curve.of(Segment(a.action_id, 5, 10) for a in actions if a.item == name)
        for name in ("t", "b")
    }
    for order in (("b", "t"), ("t", "b")):
        memo = {}
        trees = {
            name: whole_choice(aset, curves, name, 1, memo=memo, want_children=True)
            for name in order
        }
        assert trees["t"].action_id == "z_exit"
        assert trees["b"].children[0].action_id == "z_exit"
        assert trees["b"].cost == 5


def test_parallel_segment_preserves_cost_and_variance() -> None:
    seg = Segment(
        "parallel", 4, 10, fixed=(("setup", 3),), cv=0.5,
        members=(("a", 8), ("b", 8)),
    )
    c = whole_choice(ActionSet("race", ()), {"t": Curve.of([seg])}, "t", 2)
    assert c.cost == c.own_cost == 11
    assert c.variance == c.own_variance == 8
    assert c.calls == 2


@pytest.mark.parametrize("reverse", [True, False])
def test_shared_site_can_beat_direct_route_after_dedupe(reverse: bool) -> None:
    """两条支路都用一次站点，去重后比直接购买便宜，方差也只收一次。"""
    needs = (Requirement("a", 1, MODE_PER_USE), Requirement("b", 1, MODE_PER_USE))
    aset, result = _solved([
        Action("buy", "minecraft:t", 15, {"minecraft:t": 1}),
        Action("make", "minecraft:t", 1, {"minecraft:t": 1},
               requires=needs[::-1] if reverse else needs),
        Action("get_a", "a", 1, {"a": 1}, requires=(Requirement("site", 1),)),
        Action("get_b", "b", 1, {"b": 1}, requires=(Requirement("site", 2),)),
        Action("travel:site", "site", 10, {"site": 1}, yield_cv=0.2),
    ])
    c = whole_choice(aset, result.curves, "minecraft:t", 1, want_children=True)
    assert c.action_id == "make"
    assert c.cost == 13
    assert c.variance == pytest.approx(4)
    assert sum(branch.children[0].already_paid for branch in c.children) == 1
    bundle = grade.best_bundle(aset, result.curves, {"minecraft:t": 1})
    assert bundle.cost == c.cost
    assert bundle.steps[0].action_id == c.action_id


def test_two_materials_can_share_a_trip() -> None:
    """A 单买便宜，B 必须跑一趟站点。顺路带回 A 比两件分别取最优更省。"""
    site = Requirement("site", 1, MODE_ONCE)
    aset, result = _solved([
        Action("make", "minecraft:t", 1, {"minecraft:t": 1}, requires=(
            Requirement("a", 1, MODE_PER_USE), Requirement("b", 1, MODE_PER_USE),
        )),
        Action("buy_a", "a", 8, {"a": 1}),
        Action("take_a", "a", 3, {"a": 1}, requires=(site,)),
        Action("take_b", "b", 2, {"b": 1}, requires=(site,)),
        Action("travel:site", "site", 10, {"site": 1}),
    ])
    memo = {}
    alone = whole_choice(aset, result.curves, "a", 1, memo=memo)
    both = whole_choice(aset, result.curves, "minecraft:t", 1, want_children=True, memo=memo)
    assert alone.cost == 8
    assert both.cost == 16
    assert both.children[0].action_id == "take_a"
    assert whole_choice(aset, result.curves, "a", 1, memo=memo) == alone


_REAL_GRAPH_ITEMS = (
    "minecraft:chainmail_boots",
    "minecraft:birch_hanging_sign",
    "minecraft:black_shulker_box",
    "minecraft:respawn_anchor",
    "minecraft:bamboo_shelf",
)

_needs_real_graph = pytest.mark.skipif(
    not actionsets.default_path("26.3").exists(),
    reason="需要先跑 `bg index actions` 生成落盘动作图",
)


def _real_graph():
    aset = actionsets.read(actionsets.default_path("26.3")).actionset
    curves = solve(aset, _REAL_GRAPH_ITEMS[0], 1.0, prune_dominated=True).curves
    return aset, curves


@_needs_real_graph
def test_real_graph_items_are_reachable() -> None:
    """数据完整性：这几件在完整 26.3 动作图上应可达，且自付成本之和等于总价。

    与顺序一致性分开测：数据缺口（例如缺 shulker_shell）只让本条失败。
    """
    aset, curves = _real_graph()
    for item in _REAL_GRAPH_ITEMS:
        tree = whole_choice(aset, curves, item, 1.0, want_children=True)
        assert tree.feasible, item
        # 从各步自付成本核对总价，共用的前置只付一次。
        pending = [tree]
        total = 0.0
        while pending:
            step = pending.pop()
            total += step.own_cost
            pending.extend(step.children)
        assert tree.cost == pytest.approx(total), item


@_needs_real_graph
def test_whole_order_on_real_graph() -> None:
    """逐件求解和共用缓存应得到同一棵树，反转候选和前置顺序也一样。

    不要求每件都可达：不可达的物品也必须在各种顺序下一致地不可达。
    """
    aset, curves = _real_graph()
    items = _REAL_GRAPH_ITEMS
    fresh = {item: whole_choice(aset, curves, item, 1.0, want_children=True) for item in items}
    assert any(tree.feasible for tree in fresh.values()), "动作图上没有一件可达，顺序测试失去意义"

    reversed_curves = {
        name: replace(curve, segments=curve.segments[::-1]) for name, curve in curves.items()
    }
    backwards = ActionSet(
        aset.label, tuple(replace(a, requires=a.requires[::-1]) for a in aset.actions[::-1])
    )
    for actions, lookup in ((aset, curves), (backwards, reversed_curves)):
        by_id = {a.action_id: a for a in actions.actions}
        memo = {}
        for item in reversed(items):
            tree = whole_choice(
                actions, lookup, item, 1, actions_by_id=by_id, memo=memo, want_children=True,
            )
            assert tree == fresh[item]
            bare = whole_choice(actions, lookup, item, 1, actions_by_id=by_id, memo=memo)
            assert bare.cost == tree.cost and bare.variance == tree.variance
            assert not bare.children


def test_wider_budget_after_cheap_root_and_shared_memo() -> None:
    """低预算查询裁掉的候选，在排除首选来源时仍须能够找回。"""
    aset, result = _solved([
        Action("cheap", "t", 2.0, {"t": 1}),
        Action("backup", "t", 1.0, {"t": 1}, requires=(Requirement("x", 3, MODE_PER_USE),)),
        Action("costly", "t", 20.0, {"t": 1}),
        Action("get_x", "x", 3.0, {"x": 1}),
    ], target="t")
    memo = {}
    def pick(*exclude):
        return whole_choice(aset, result.curves, "t", 1, memo=memo, exclude=frozenset(exclude))

    assert pick().cost == 2.0
    assert pick("cheap").cost == 10.0
    assert pick("cheap", "backup").cost == 20.0
    assert pick().cost == 2.0


def _manual_curves(actions) -> tuple[ActionSet, dict[str, Curve]]:
    aset = ActionSet("cyclic", tuple(actions))
    by_item: dict[str, list[Segment]] = {}
    for action in actions:
        for item, amt in action.yields.items():
            by_item.setdefault(item, []).append(
                Segment(action.action_id, action.cost / amt, float("inf"), label=action.action_id)
            )
    return aset, {name: Curve.of(segs) for name, segs in by_item.items()}


def test_discrete_amplifying_cycle_keeps_finite_bootstrap() -> None:
    """离散增益环：need=1..4 退回出口，从 5 件起合法启动环（22 TU < 25 TU）。"""
    aset, curves = _manual_curves([
        Action("trade:tprod", "t", 5.0, {"t": 3.0}, requires=(Requirement("c", 1.0, MODE_PER_USE),)),
        Action("trade:cprod", "c", 2.0, {"c": 3.0}, requires=(Requirement("t", 2.0, MODE_PER_USE),)),
        Action("craft:exit", "t", 5.0, {"t": 1.0}),
    ])
    for need in (1.0, 2.0, 3.0, 4.0):
        choice = whole_choice(aset, curves, "t", need)
        assert choice.action_id == "craft:exit"
        assert choice.cost == pytest.approx(5.0 * need)
    choice = whole_choice(aset, curves, "t", 5.0, want_children=True)
    assert choice.action_id == "trade:tprod"
    assert choice.calls == pytest.approx(2.0)
    assert choice.cost == pytest.approx(22.0)


@pytest.mark.parametrize("yield_amount", [3.0, 100.0])
def test_divisible_amplifying_cycle_falls_back_to_finite_exit(yield_amount: float) -> None:
    """纯可分割增益环不能靠浮点下溢到 0.0 给出非法极限，也不得 RecursionError。"""
    aset, curves = _manual_curves([
        Action("mine:tprod", "t", 5.0, {"t": yield_amount}, requires=(Requirement("c", 1.0, MODE_PER_USE),)),
        Action("craft:cprod", "c", 2.0, {"c": yield_amount}, requires=(Requirement("t", 2.0, MODE_PER_USE),)),
        Action("craft:exit", "t", 5.0, {"t": 1.0}),
    ])
    for order in ([("t", 5.0), ("c", 3.0)], [("c", 3.0), ("t", 5.0)]):
        memo = {}
        got = {
            name: whole_choice(aset, curves, name, need, memo=memo, want_children=True)
            for name, need in order
        }
        assert got["t"].action_id == "craft:exit"
        assert got["t"].cost == pytest.approx(25.0)
        assert got["c"].action_id == "craft:cprod"
        assert got["c"].cost == pytest.approx((2.0 + 10.0) * (3.0 / yield_amount))


def test_divisible_amplifying_cycle_preserves_acyclic_alternative_and_order_independence() -> None:
    """可分割增益环内若有不闭合环的合法替代来源，应选中它且共享 memo 仍与顺序无关。"""
    aset, curves = _manual_curves([
        Action("mine:tprod", "t", 5.0, {"t": 3.0}, requires=(Requirement("c", 1.0, MODE_PER_USE),)),
        Action("craft:cprod", "c", 2.0, {"c": 3.0}, requires=(Requirement("t", 2.0, MODE_PER_USE),)),
        Action("craft:c_direct", "c", 5.0, {"c": 1.0}),
        Action("craft:exit", "t", 5.0, {"t": 1.0}),
    ])
    for order in ([("t", 5.0), ("c", 3.0)], [("c", 3.0), ("t", 5.0)]):
        memo = {}
        got = {
            name: whole_choice(aset, curves, name, need, memo=memo, want_children=True)
            for name, need in order
        }
        assert got["t"].action_id == "mine:tprod"
        assert got["t"].children[0].action_id == "craft:c_direct"
        assert got["t"].cost == pytest.approx(50.0 / 3.0)
        assert got["c"].action_id == "craft:cprod"
        assert got["c"].children[0].action_id == "craft:exit"
        assert got["c"].cost == pytest.approx(12.0)


def test_zero_cost_float_drift_cycle_terminates() -> None:
    """零成本 1/49 × 49 浮点舍入漂移环不能靠微小漂移无限展开，应退回有限出口。"""
    aset, curves = _manual_curves([
        Action("craft:a_to_b", "a", 0.0, {"a": 49.0}, requires=(Requirement("b", 1.0, MODE_PER_USE),)),
        Action("craft:b_to_a", "b", 0.0, {"b": 1.0}, requires=(Requirement("a", 49.0, MODE_PER_USE),)),
        Action("craft:exit_a", "a", 5.0, {"a": 1.0}),
    ])
    choice = whole_choice(aset, curves, "a", 1.0, want_children=True)
    assert choice.action_id == "craft:exit_a"
    assert choice.cost == pytest.approx(5.0)


def test_zero_cost_mixed_expanding_cycle_does_not_overflow() -> None:
    """零成本混合（离散+可分割）膨胀环不能把 need 翻倍到 inf 导致 OverflowError。"""
    aset, curves = _manual_curves([
        Action("craft:exit_i0", "i0", 1.0, {"i0": 1.0}),
        Action("trade:e0", "i1", 0.0, {"i1": 5.0}, requires=(Requirement("i0", 2.0, MODE_ONCE),)),
        Action("trade:e2", "i0", 0.0, {"i0": 1.0}, requires=(Requirement("i1", 3.0, MODE_PER_USE),)),
        Action("craft:e6", "i1", 0.0, {"i1": 3.0}, requires=(Requirement("i0", 2.0, MODE_PER_USE),)),
    ])
    choice = whole_choice(aset, curves, "i0", 1.0, want_children=True)
    assert choice.action_id == "craft:exit_i0"
    assert choice.cost == pytest.approx(1.0)


