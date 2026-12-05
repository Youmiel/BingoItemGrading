"""两处「按层累加」的来源：袭击按波次、村民交易按等级。

两者都是**有顺序**的获取方式，不能把最终一层的产出摊到前面：
- 袭击想拿第 7 波的唤魔者，前 6 波必须打完；但只想拿第 5 波那 1 只时不必陪跑。
- 4 级交易要先升到 4 级，而升级本身要付出前面各级的一次交易对价。
"""

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path

import pytest
from bingo_grading import gamedata, grade
from bingo_grading.case.context import CaseContext
from bingo_grading.plan import solve
from bingo_grading.sources import actions

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "stats" / "26.3"
INDEX = ROOT / "build" / "26.3" / "source_index.jsonl"

needs_data = pytest.mark.skipif(
    not SNAPSHOT.exists() or not INDEX.exists(),
    reason=f"缺少快照 {SNAPSHOT} 或来源索引 {INDEX}",
)


@pytest.fixture(scope="module")
def ctx() -> CaseContext:
    return CaseContext.load(SNAPSHOT)


@needs_data
def test_raid_emits_one_action_per_target_wave(ctx: CaseContext) -> None:
    """袭击按波次给出多个截断点，而不是只有「打完整场」一条。"""
    raids = ctx.raid_spawns("minecraft:evoker")
    assert raids, "唤魔者应当出现在袭击刷怪表里"
    _holder, _rule, per_wave_total, per_wave_target = raids[0]
    assert per_wave_total == sorted(per_wave_total), "波次必须按序号升序"
    assert [wave for wave, _ in per_wave_target], "目标生物应当有非零波次"

    built = actions.build(ctx, "minecraft:totem_of_undying")
    raid_actions = [
        action
        for action in built.bundle.actions
        if action.action_id.startswith("raid:") and action.item == "minecraft:totem_of_undying"
    ]
    # 每个「目标数量变化的波次」各一条，不是整场一条。
    assert len(raid_actions) == len(per_wave_target)
    costs = [action.cost for action in raid_actions]
    yields = [action.yields["minecraft:totem_of_undying"] for action in raid_actions]
    assert costs == sorted(costs), "越往后打越贵"
    assert yields == sorted(yields), "越往后打产出越多"


@needs_data
def test_raid_batches_are_not_pruned_as_dominated(ctx: CaseContext) -> None:
    """打完整场单价最低、但起步价最高，不能因此把中途收工的截断点剪掉。"""
    built = actions.build(ctx, "minecraft:totem_of_undying")
    aset = built.actionset()
    solved = solve(aset, "minecraft:totem_of_undying", 1.0)
    curve = solved.curves["minecraft:totem_of_undying"]
    raid_segments = [seg for seg in curve.segments if seg.action_id.startswith("raid:")]
    assert len(raid_segments) >= 2, "至少要有「中途收工」与「打完整场」两个候选"


@needs_data
def test_raid_whole_cost_does_not_shrink_by_sharing_one_event(ctx: CaseContext) -> None:
    """一次袭击出 4 个图腾，但拿 1 个不等于「整场 ÷ 4」——除非真的打完整场。"""
    built = actions.build(ctx, "minecraft:totem_of_undying")
    aset = built.actionset()
    solved = solve(aset, "minecraft:totem_of_undying", 1.0)
    one, action_id, _, _ = grade.best_whole_cost(
        aset, solved.curves, "minecraft:totem_of_undying", 1.0
    )
    assert one is not None
    action = next(a for a in aset.actions if a.action_id == action_id)
    calls = math.ceil(1.0 / action.effective_yield(action.item) - 1e-9)
    assert one >= action.cost * calls - 1e-6, (
        "整次成本至少要覆盖向上取整后的调用次数"
    )


@needs_data
def test_trade_levels_are_cumulative(ctx: CaseContext) -> None:
    """4 级交易挂一个「村民已到 4 级」的 once 前置，而不是把升级费并进单价。"""
    built = actions.build(ctx, "minecraft:ender_pearl")
    trades = [
        action
        for action in built.bundle.actions
        if action.action_id.startswith("trade:cleric/4")
        and action.item == "minecraft:ender_pearl"
    ]
    assert trades, "4 级牧师应当有末影珍珠报价"
    action = trades[0]
    once = {req.item for req in action.requires if req.mode == "once"}
    assert "capability:villager:cleric/4" in once, f"缺等级前置：{once}"
    # 购买对价只该是本级那 5 个绿宝石，不能再叠加升级费。
    per_use = {req.item: req.qty for req in action.requires if req.mode == "per_use"}
    assert per_use == {"minecraft:emerald": 5.0}, per_use


@needs_data
def test_training_trades_off_emerald_from_selling(ctx: CaseContext) -> None:
    """卖货换绿宝石的报价升级时只要原材料：卖来的绿宝石抵扣了开销。"""
    built = actions.build(ctx, "minecraft:ender_pearl")
    train = [
        action
        for action in built.bundle.actions
        if action.action_id.startswith("train:2:")
        and action.item == "capability:villager:cleric/2"
        and any(req.item == "minecraft:rotten_flesh" for req in action.requires)
    ]
    assert train, "卖腐肉换绿宝石那条升级动作应当存在"
    action = train[0]
    needs = {req.item for req in action.requires}
    assert "minecraft:rotten_flesh" in needs, f"卖腐肉换绿宝石那条才对：{needs}"
    assert "minecraft:emerald" not in needs, "卖来的绿宝石应当抵扣掉，不该再要求"


@needs_data
def test_each_level_offer_is_a_level_candidate(ctx: CaseContext) -> None:
    """同一般级的多条报价各造一条升级动作，让引擎比价而不是构建时拍一条。"""
    built = actions.build(ctx, "minecraft:ender_pearl")
    level3 = [
        action
        for action in built.bundle.actions
        if action.action_id.startswith("train:3:")
        and action.item == "capability:villager:cleric/3"
    ]
    assert len(level3) >= 2, f"2 级至少两条可升级报价，实际 {len(level3)}"
    # 其中既有花绿宝石的，也有卖货换绿宝石的。
    needs = [{req.item for req in action.requires} for action in level3]
    assert any("minecraft:emerald" in items for items in needs)
    assert any("minecraft:gold_ingot" in items for items in needs)


def test_villager_level_thresholds_are_cumulative() -> None:
    """等级门槛是累计经验：1→5 级分别补 10 / 60 / 80 / 100。"""
    xp_at = actions._xp_at
    assert xp_at(1) == 0.0
    assert xp_at(2) - xp_at(1) == 10.0
    assert xp_at(3) - xp_at(2) == 60.0
    assert xp_at(4) - xp_at(3) == 80.0
    assert xp_at(5) - xp_at(4) == 100.0


@needs_data
def test_low_level_trade_has_no_level_cost(ctx: CaseContext) -> None:
    """1 级交易不用升级，前置里不该出现别的等级的对价。"""
    built = actions.build(ctx, "minecraft:redstone")
    trade = next(
        action
        for action in built.bundle.actions
        if action.action_id.startswith("trade:cleric/1")
        and action.item == "minecraft:redstone"
    )
    assert [req.item for req in trade.requires if req.mode == "per_use"] == [
        "minecraft:emerald"
    ]


@needs_data
def test_armorer_master_level_is_reachable_by_restocking(ctx: CaseContext) -> None:
    """armorer 4→5 靠「跨天补货」打通，而不是把两条报价拼成一次。

    4 级只有两条报价（`xp=15`、`max_uses=3`），一天最多成交
    `2 × 3 = 6` 次 = 90 XP，而 4→5 要 100 XP。缺的 10 点只能落在第二天，
    所以这条升级动作必须付一个游戏日的等待；当天就能做完的升级动作不该出现在
    这个等级上（那等于凭空多出一次补货额度）。
    """
    built = actions.build(ctx, "minecraft:diamond_helmet")
    trains = [
        action
        for action in built.bundle.actions
        if action.action_id.startswith("train:5:")
        and action.item == "capability:villager:armorer/5"
    ]
    assert trains, "armorer 4→5 应当能造出升级动作（否则钻石头盔只能合成）"
    day = gamedata.SECONDS_PER_GAME_DAY
    for action in trains:
        assert action.cost == 0.0 or action.cost >= day - 1e-6, (
            f"{action.action_id} 成本 {action.cost} 既没当天做完、也不够一天等待"
        )
    # 4 级那两条报价一天只够 90/100，必须跨天——它们是「只看本级」的坏答案。
    level4 = [a for a in trains if "/4/" in a.action_id]
    assert level4 and all(a.cost >= day - 1e-6 for a in level4), (
        "4 级报价应当仍需跨天：" + str([(a.action_id, a.cost) for a in level4])
    )
    # 但升级保留旧报价：3 级那条 20 XP × 12 次的报价在手，够本级的 5 次，
    # **不需要等**。这才是最优答案，缺了它就凭空多出一天（1200 TU）。
    same_day = [a for a in trains if a.cost < day - 1e-6]
    assert same_day, (
        "低等级报价的剩余额度应当免掉等待：" + str([(a.action_id, a.cost) for a in trains])
    )
    assert any("armorer/3/diamond_emerald" in a.action_id for a in same_day), (
        "免等待的那条应当是 3 级 diamond_emerald：" + str([a.action_id for a in same_day])
    )

    # 交易本身仍必须挂等级前置，不能按低等级价成交。
    trade = next(
        action
        for action in built.bundle.actions
        if action.action_id.startswith("trade:armorer/5")
        and action.item == "minecraft:diamond_helmet"
    )
    once = {req.item for req in trade.requires if req.mode == "once"}
    assert "capability:villager:armorer/5" in once, f"缺等级前置：{once}"


def test_training_action_pays_wait_when_stock_runs_out() -> None:
    """一条报价一天不够用时，升级动作按跨天补货付等待。

    直接构造一条 `xp=15`、`max_uses=3` 的报价：一天 6 次 = 90 经验，
    而 4→5 要 100 → 需要 7 次交易、落到第二天，付一个游戏日。
    经验少到当天够时不该付等待。
    """
    offer = {
        "wants": [{"id": "minecraft:emerald", "count": 8}],
        "gives": {"id": "minecraft:diamond_helmet", "count": 1},
        "xp": 15.0,
        "max_uses": 3,
        "trade": "armorer/4/emerald_enchanted_diamond_helmet",
    }

    class _Sink:
        def __init__(self) -> None:
            self.actions = []

        def emit(self, action) -> None:
            self.actions.append(action)

    day = gamedata.SECONDS_PER_GAME_DAY

    sink = _Sink()
    made = actions._emit_training_actions(
        None, sink, 4, 100.0, [offer], "capability:villager:armorer/5", None
    )
    assert made == 1
    action = sink.actions[0]
    assert action.cost >= day - 1e-6, f"7 次要跨天，成本应有等待：{action.cost}"
    emerald = next(r for r in action.requires if r.item == "minecraft:emerald")
    assert emerald.qty == 7 * 8, "需要的交易次数是 ceil(100/15)=7 次"

    # 需求降到一天能做完（6 次 = 90 仍不够，但 5 次 75 也不够）——
    # 取 45 经验 = 3 次，当天可完成，不该有等待。
    sink2 = _Sink()
    actions._emit_training_actions(
        None, sink2, 4, 45.0, [offer], "capability:villager:armorer/5", None
    )
    assert sink2.actions[0].cost == 0.0


def test_stock_is_shared_across_levels_of_one_chain() -> None:
    """额度按报价算、不按等级算：同一条报价被几级拿去升级，次数要累加。

    构造一条 2 级报价（`xp=5`、`max_uses=16` → 每天 32 次）。它能把村民送到
    3、4、5 级，每级各要 12 / 16 / 20 次，单步都没超 32，累计 48 次却超了。
    升级到 4 级（`prev=3`）时只扣前一级的 12 次，当天做得完；
    升级到 5 级（`prev=4`）要扣 12+16=28 次，只剩 4 次 → 必须跨天。
    """
    offer = {
        "wants": [{"id": "minecraft:raw_chicken", "count": 14}],
        "gives": {"id": "minecraft:emerald", "count": 1},
        "xp": 5.0,
        "max_uses": 16,
        "trade": "butcher/2/emerald_cooked_chicken",
    }

    class _Sink:
        def __init__(self) -> None:
            self.actions = []

        def emit(self, action) -> None:
            self.actions.append(action)

    day = gamedata.SECONDS_PER_GAME_DAY

    # 升到 4 级：前一级只用了 12 次，剩 20 次，本级要 16 次 → 当天完成。
    sink = _Sink()
    actions._emit_training_actions(
        None, sink, 3, 80.0, [offer], "capability:villager:butcher/4", None
    )
    assert sink.actions[0].cost == 0.0, sink.actions[0].cost

    # 升到 5 级：前两级占掉 12+16=28 次，只剩 4 次，本级要 20 次 → 跨一天。
    sink2 = _Sink()
    actions._emit_training_actions(
        None, sink2, 4, 100.0, [offer], "capability:villager:butcher/5", None
    )
    assert sink2.actions[0].cost >= day - 1e-6, sink2.actions[0].cost

    # 本级报价（未在其他等级用过）不该被预扣：`butcher/4/...` 解锁于 4 级，
    # 升到 5 级时前面没有更早的占用。
    own_level = dict(offer)
    own_level["trade"] = "butcher/4/emerald_cooked_porkchop"
    own_level["xp"] = 5.0
    own_level["max_uses"] = 16
    sink3 = _Sink()
    actions._emit_training_actions(
        None, sink3, 4, 100.0, [own_level], "capability:villager:butcher/5", None
    )
    assert sink3.actions[0].cost == 0.0, sink3.actions[0].cost


def test_training_materials_are_consumed_not_shared() -> None:
    """升级对价是**消耗品**，必须走 `per_use`；只有等级能力才是 `once`。

    `once` 在整次口径里会被 `plan/whole.py::dedupe_once_costs` 按物品名去重
    ——同一份材料被几个等级各要一批时，后面的会被「前面已经付过」记成 0。
    armorer 4→5 的链要 8 / 10 / 8 / 12 四批绿宝石，写成 `once` 只收前两批，
    整条路线从 816.81 掉到 527.72。

    这一条与 `_trade()`（购买动作）的口径必须一致：对价 `per_use`、
    capability `once`。全仓其余来源族（`crops.py` 种子、`mobs.py` 桶、
    `structures.py` 地图）也都是这个分工。
    """
    offer = {
        "wants": [{"id": "minecraft:emerald", "count": 8}],
        "gives": {"id": "minecraft:emerald", "count": 1},
        "xp": 15.0,
        "max_uses": 3,
        "trade": "armorer/4/emerald_enchanted_diamond_boots",
    }

    class _Sink:
        def __init__(self) -> None:
            self.actions = []

        def emit(self, action) -> None:
            self.actions.append(action)

    sink = _Sink()
    actions._emit_training_actions(
        None,
        sink,
        4,
        45.0,
        [offer],
        "capability:villager:armorer/5",
        "capability:villager:armorer/4",
    )
    action = sink.actions[0]
    modes = {req.item: req.mode for req in action.requires}
    assert modes["minecraft:emerald"] == "per_use", modes
    assert modes["capability:villager:armorer/4"] == "once", modes


@needs_data
def test_trade_purchase_carries_stock_and_retry_cost(ctx: CaseContext) -> None:
    """采购动作要带两样东西：`max_uses` 库存上限，以及「养几个村民才碰到」的重试成本。

    两者是乘法关系、不是二选一：

    - **村民数量**回答「这个村民身上有没有这条报价」，池大于槽位数时要养
      `池大小 / 槽位数` 个（`VILLAGER_TRADE_SLOTS = 2`）；
    - **`max_uses`** 回答「它还能给你几件」，每个村民各有一份库存。

    1 级不放大村民数：没交易过的村民拆掉工作站点会重新抽报价，而「开始交易」
    才是锁定报价的动作。2 级往上不行——升到那一级必须先交易过。
    """
    built = actions.build(ctx, "minecraft:desert_village_map")
    trade = next(
        action
        for action in built.bundle.actions
        if action.action_id.startswith("trade:cartographer/2")
    )
    # cartographer/2 池里 8 条报价、2 个槽位 -> 期望 4 个村民。
    once = {
        req.item: req.qty for req in trade.requires if req.mode == "once"
    }
    villager = once["capability:villager:cartographer/2"]
    assert villager == 4.0, once
    # capacity = max_uses(12) x 4 个村民
    assert trade.capacity == 48.0, trade.capacity

    # 1 级：池 2 条（cartographer/1），不够放大，村民数保持 1。
    built_one = actions.build(ctx, "minecraft:map")
    trade_one = next(
        action
        for action in built_one.bundle.actions
        if action.action_id.startswith("trade:cartographer/1")
    )
    assert trade_one.capacity == 12.0, trade_one.capacity
    assert not [r for r in trade_one.requires if r.item.startswith("capability:villager:")], (
        "1 级不该挂等级能力前置"
    )


def test_level_one_trade_needs_one_villager() -> None:
    """1 级即使池子很大也不放大村民数（能靠拆工作站点重新抽报价）。

    直接构造：`_trade()` 的池大小来自 `_all_offers_for()`，这里只验证判定式。
    """
    slots = gamedata.VILLAGER_TRADE_SLOTS
    assert slots == 2
    # 池 5 条、1 级 -> 1 个村民；2 级 -> 2.5 个
    for level, pool, expected in ((1, 5, 1.0), (2, 5, 2.5), (1, 37, 1.0)):
        villagers = pool / slots if level > 1 and pool > slots else 1.0
        assert villagers == expected, (level, pool, villagers)


@needs_data
def test_profession_without_offers_cannot_climb() -> None:
    """连一条报价都没有时，能力造不出来并记账。

    与补货无关：**次数不够**靠跨天补货解决（见
    `test_armorer_master_level_is_reachable_by_restocking`），只有「根本没有
    任何报价」才会让能力缺席。能力缺席时路线因不可达被标出，而不是悄悄按低等级价成交。
    """

    class _Store:
        rows: dict = {}

    class _Ctx:
        store = _Store()

    class _Sink:
        def __init__(self) -> None:
            self.uncovered = Counter()

        def emit(self, action) -> None:
            raise AssertionError("没有报价时不该造出升级动作")

    result = _Sink()
    got = actions._villager_level_capability(_Ctx(), result, set(), "nonexistent", 2)
    assert got is None
    assert result.uncovered["缺升到 2 级的交易报价:nonexistent"] == 1
