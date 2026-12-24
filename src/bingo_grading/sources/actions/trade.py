"""村民交易：报价、等级爬升、职业能力。"""

from __future__ import annotations

import math
from bingo_grading import enchantments as _enchantments
from bingo_grading import gamedata, mining_facts
from bingo_grading.case.context import CaseContext
from bingo_grading.case.sources import seconds
from bingo_grading.plan import Action, Requirement
from bingo_grading.plan.actions import MODE_ONCE, MODE_PER_USE
from bingo_grading.sources import index as source_index

from .capabilities import _ensure_capability
from .common import WANDERING_TRADER, WANDERING_TRADER_CAP, _short
from .graph import GraphActions




def _want_entries(value: object) -> tuple[dict, ...]:
    """报价槽位归一：上游有时给数组，有时给单个对象（附魔书那条就是对象）。"""
    if isinstance(value, dict):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, dict))
    return ()



def _trade(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    pack: str,
    once_caps: set[str],
) -> Action | None:
    """交易来源：报价里写了「给几件、要几个什么」。

    报价按职业/等级汇总在 `trade_offer` 里，玩家到村庄就能开界面，
    所以前置是一趟村庄（`capability:minecraft:villages`，`once`），
    跟箱子共用同一笔；要的绿宝石作为 `per_use` 前置，由别的来源定价。
    """
    subject = record.subject
    offers: list[dict] = []
    matched = ""
    for candidate in _trade_candidates(subject):
        found = _offers_for(ctx, candidate, record.item)
        if found:
            offers, matched = found, candidate
            break
    if not offers:
        result.uncovered[f"报价里没有该物品:{subject}"] += 1
        return None

    profession = matched.split(":")[-1].split("/")[0]
    level = _trade_level(matched)
    # 每级只解锁 `VILLAGER_TRADE_SLOTS` 个槽位；池比它大时，这一条是**抽到才有**
    # 的报价，所以要按「期望养几个村民」放大村民数（见 `gamedata` 的常量注释）。
    #
    # 1 级不用放大：还没交易过的村民拆掉工作站点会重新抽报价，
    # 而「开始交易」才是锁定报价的动作。2 级往上不行——升到那一级必须先交易过。
    pool = _all_offers_for(ctx, matched)
    pool_size = len({str(o.get("trade") or i) for i, o in enumerate(pool)})
    if level > 1 and pool_size > gamedata.VILLAGER_TRADE_SLOTS:
        villagers = pool_size / gamedata.VILLAGER_TRADE_SLOTS
    else:
        villagers = 1.0
    if profession == WANDERING_TRADER:
        # 流浪商人不是结构，没有「去哪找」的间距可查——他是随机遭遇。
        # 前置故意不造来源动作，路线会被引擎判为不可达（并可在 `skipped` 里看到），
        # 而不是被伪装成「去趟村庄就有」。数据接上了，缺的是「遭遇频率」建模。
        cap = WANDERING_TRADER_CAP
        where = "流浪商人"
        # 9 条报价固定（2 收 + 2 特殊卖 + 5 普通卖），但具体是哪 9 条是随机的，
        # 而且没有「重新抽」的机制可用（他每 3 天来一次、位置随机）。
        villagers = 1.0
    else:
        cap = _ensure_capability(
            ctx, result, once_caps, "minecraft:villages", route="surface"
        )
        where = f"村庄的 {_short(subject)}"
    # 查不到到村庄的路程时不能按免费到达生成路线。
    if cap is None:
        return None
    # 等级门槛对所有报价相同，只造一次（`_villager_level_capability` 自带去重）。
    trained: str | None = None
    if level > 1:
        # 等级门槛单独造一条动作（见 `_villager_level_capability()`），
        # 在交易动作上挂在 `once` 上：同一批村民能连续交易多件，不按调用次数
        # 重复养（库存额度由 `capacity = stock × villagers` 限制）。
        # 不能并进 `per_use` —— 那等于每买一件都重新养一遍村民。
        #
        # **村民数量要跟着等级门槛一起放大**：`capability:villager:<职业>/<级>`
        # 本来就把「养一个村民到这一级」算进了成本，所以 qty=villagers 是
        # 「养 villagers 个这样的村民」（链内上一级按 `per_use` 各自计费）。
        # 两者不能各写一半（只放大村庄前置、不放大等级能力，会让高等级物品反而更便宜）。
        base = _villager_level_capability(
            ctx, result, once_caps, profession, level
        )
        # **造不出来也必须挂上前置**。等级不会凭空出现：`capability:` 在图上
        # 没有产出动作时，引擎会把这条交易判成不可达、整条路线被丢掉，
        # 而不是悄悄按低等级的价格算。
        #
        # 早先写成 `if trained:`，于是「4→5 级这一级怎么刷都不够经验」的
        # 职业（armorer：两条报价 15 XP × 3 次 = 90 < 100）被静默降级——
        # `diamond_helmet` 按 1 级价 127 TU 出现在全库表里，而把它养到 4 级
        # 本身就要 84 个绿宝石。机制侧的错误不能靠「路线看着还行」蒙混过去。
        #
        # 现在 4→5 已经造得出来：`_emit_training_actions` 按
        # `TRADE_RESTOCK_PER_DAY` 允许跨天补货，差的 10 点经验落在第二天。
        # 仍保留 `or ...` 兜底：万一某职业连一条报价都没有，不能让路线悄悄
        # 按低等级价成交。
        trained = base or f"capability:villager:{profession}/{level}"

    # **每条报价各造一条动作**，由引擎比价挑最便宜的。
    #
    # 早先写成 `max(offers, key=lambda o: o["gives"]["count"])` 只留一条，
    # 而 13 组多报价全是「卖货换绿宝石」、`gives.count` 全是 1，`max()` 并列时
    # 取数据第一行——等于按文件顺序随便挑一条，其余静默丢弃。实测 `farmer/1`
    # 因此选中「15 甜菜根」（844 TU），而最便宜的「26 马铃薯」只要 53 TU，差 15.8 倍；
    # 绿宝石是所有交易的核心货币，这条错价会传导到全部靠交易获取的物品。
    #
    # 与 `_emit_training_actions` 的口径一致：那里也是每条报价一条动作。
    built: list[Action] = []
    for offer in sorted(offers, key=lambda item: str(item.get("trade") or "")):
        gives = offer.get("gives") or {}
        amount = float(gives.get("count", 1))
        # 对价有两处：`wants`（主槽位）与 `additional_wants`（第二槽位）。
        # 附魔书的报价就是「绿宝石 + 书」，只读 `wants` 会把书这项丢掉。
        entries = _want_entries(offer.get("wants")) + _want_entries(
            offer.get("additional_wants")
        )
        wants = [
            (entry["id"], float(entry["count"]))
            for entry in entries
            # 数量为 0 的对价是「卖货换绿宝石」那条路的残留（`gives` 记负需求，
            # 抵扣到 0 之后剩一行空需求）。`Requirement` 要求用量为正，
            # 不滤掉会在全库构建时直接抛 `ActionError`。
            if float(entry.get("count") or 0) > 0
        ]
        # 但**数量 0 也可能是价格没解出来**：附魔书那条报价原来上游给的是
        # `{"count": 0, "id": "minecraft:emerald"}`，真实价格由
        # `enchant_randomly` 的附魔决定。现在 RA 带了 `price_model`，统计导入时
        # 会用附魔数据包算出期望绿宝石价（随机附魔书平均 ~21.2，不是区间中点 35）；
        # 没有 `price_model` 且数量为 0 时才记账并让这条报价缺席。
        unpriced = sorted(
            {
                entry["id"]
                for entry in entries
                if not float(entry.get("count") or 0) > 0 and entry.get("id")
            }
        )
        trade_id = str(offer.get("trade") or "")
        if not wants:
            result.uncovered[
                f"报价无对价:{subject}"
                + (f"（缺数量：{'、'.join(unpriced)}）" if unpriced else "")
            ] += 1
            continue
        if unpriced:
            # 有对价解不出数量（附魔书的绿宝石就是这种）：只算另一半会给出
            # 「一本书换一本附魔书」的错价，比缺席更糟。记账并跳过这条报价。
            result.uncovered[f"报价对价不完整:{subject}:{'、'.join(unpriced)}"] += 1
            continue
        # 带 `price_model` 的附魔书交易：绿宝石对价按期望价覆盖（而非 RA 区间中点）。
        if wants and offer.get("price_model"):
            expected_price = _offer_price_model_expected(
                offer, _enchantments.load(ctx.pack_version())
            )
            if expected_price is not None:
                wants = [
                    (name, expected_price if name == "minecraft:emerald" else qty)
                    for name, qty in wants
                ]
        requires = [Requirement(name, qty, MODE_PER_USE) for name, qty in wants]
        if cap:
            requires.append(Requirement(cap, villagers, MODE_ONCE))
        if trained:
            requires.append(Requirement(trained, villagers, MODE_ONCE))
        detail = "、".join(f"{qty:g}×{_short(name)}" for name, qty in wants)
        if villagers > 1:
            detail = f"{detail}（要养 {villagers:g} 个村民才碰到这条报价）"
        if trained:
            detail = f"{detail}（需村民 {level} 级）"
        # `max_uses` 是**一批库存**的上限。养了 `villagers` 个村民就有这么多份库存，
        # 所以容量跟着村民数放大——两者是乘法关系，不是二选一：
        # 「这个村民身上有没有这条报价」看村民数，「它还能给你几件」看 `max_uses`。
        stock = offer.get("max_uses")
        stock = int(stock) if isinstance(stock, (int, float)) and stock > 0 else 1
        built.append(
            Action(
                action_id=(
                    f"trade:{_short(subject)}:{_short(record.item)}:"
                    f"{_short(trade_id)}"
                ),
                item=record.item,
                cost=seconds(gamedata.TRADE_SECONDS),
                yields={record.item: amount},
                capacity=stock * villagers,
                requires=tuple(requires),
                label=f"跟{where}换：{detail} → {amount:g} 个",
                source=f"trade_offer:{subject}",
            )
        )
    if not built:
        return None
    # 其余报价直接发进图里；返回第一条给调用方（`visit` 还会再 emit 一次，
    # `emit` 按「ID + 物品」去重，重复的那条会被跳过并记账）。
    result.emit(*built[1:])
    return built[0]



# 村民升级需要的交易次数。Minecraft 的经验机制很难离线算，这里不做经验建模，
# 只保留一个可核对的上界：**每级只交易一次就升下一级**。
# 实际 1→2 级要 2 次交易，所以这是**下界**（偏乐观），真实代价只会更高。
#
# 上界本身已经不用了：`_emit_training_actions` 按 `max_uses × TRADE_RESTOCK_PER_DAY`
# 算每天能成交几次，不够就等下一个游戏日。「交易一次就升级」那种乐观口径
# 只在没有经验数据时需要，而现在数据侧一律补全（`DEFAULT_XP`）。


def _trade_level(subject: str) -> int:
    """`minecraft:cleric/4` → 4；取不到就返回 1（视为无前置）。"""
    _, _, rest = subject.partition(":")
    _, sep, level = rest.partition("/")
    if not sep:
        return 1
    try:
        return max(1, int(level))
    except ValueError:
        return 1



def _offer_level(trade_id: str, *, default: int) -> int:
    """报价 id 里的等级：`minecraft:armorer/3/diamond_emerald` → 3。

    升到高级时可能用低等级的报价（升级保留旧报价），标签要写对是那一级的，
    否则读图的人会以为用了本级那条。取不到就用 `default`（本级）。

    **命名空间可省略**：`trade` 字段有时带 `minecraft:`、有时只是一个裸路径
    （测试与手写数据都不带）。用 `split(":")[-1]` 而不是 `partition(":")[2]`
    ——后者在没有冒号时给空串，会把 `butcher/2/...` 误判成「本级」。
    """
    rest = str(trade_id).split(":")[-1]
    segs = rest.split("/")
    if len(segs) >= 2 and segs[1].isdigit():
        return int(segs[1])
    return default



def _all_offers_for(ctx: CaseContext, subject: str) -> list[dict]:
    """某职业/等级的全部报价（不限物品）。"""
    for row in ctx.store.of("trade_offer", subject):
        return [entry for entry in (row.value.get("offers") or ()) if isinstance(entry, dict)]
    return []



def _offers_up_to(ctx: CaseContext, profession: str, level: int) -> list[dict]:
    """升到 `level` 级时**手上所有**报价：1..level 级全都能用。

    升级会保留旧报价（wiki Trading §Level：「gaining up to two new trades
    **while retaining its existing trades**」），所以 4 级村民的交易界面里
    1~4 级的报价同时存在，额度也各自独立（`max_uses` 是按报价算的）。

    这一条不是细节，它决定了「要不要跨天等补货」。`armorer` 4→5 需要 100
    经验，4 级两条报价（15 XP、3 次）一天只够 90；但 3 级那条
    `diamond_emerald` 是 20 XP、12 次额度，升到 4 级只用了 4 次，剩下 8 次
    足够 4→5 用 5 次——**完全不用等**。只看本级报价会凭空多出一天（1200 TU）。

    同一报价只留一次（按 `trade` 去重）：不同等级理论上不会重名，但共享报价
    组（`smith/*`）会同时挂在 toolsmith 与 weaponsmith 上，去重能挡住重复生成
    同 `action_id` 的动作。
    """
    out: list[dict] = []
    seen: set[str] = set()
    for prev in range(1, level + 1):
        for offer in _all_offers_for(ctx, f"minecraft:{profession}/{prev}"):
            key = str(offer.get("trade") or f"{prev}:{id(offer)}")
            if key in seen:
                continue
            seen.add(key)
            out.append(offer)
    return out



def _xp_at(level: int) -> float:
    """村民到 `level` 级所需的**累计**经验。"""
    table = gamedata.VILLAGER_LEVEL_XP
    if level < 0:
        return 0.0
    return table[level] if level < len(table) else table[-1]



def _villager_level_capability(
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    profession: str,
    level: int,
) -> str | None:
    """造「村民已升到 `level` 级」的 `once` 前置（已造过就复用）。

    为什么不把升级对价直接挂到交易动作上：那会把升级费并进 `per_use`，
    买第 2、3 件时又付一遍整段升级成本。交易动作把等级能力挂在 `once` 上；
    而升级链内部每一级对上一级村民的需求按 `per_use` 计价——每个村民各自
    从 1 级养上来，只有村庄行程这类共享状态走 `once`。
    前置不能和购买对价共用同一个物品名（引擎不允许同物品多模式），
    所以用一个只表示「等级到了」的构造产出来承接。

    **每一级为每条报价各造一条升级动作**，产出同一个能力。这样「花绿宝石买」
    与「卖货换绿宝石」都由引擎比价，而不是构建时拍一条——卖货那条会用
    报价里给的绿宝石**抵扣**本级的开销（`gives` 是绿宝石时记负额），
    不建模的话绿宝石需求会被高估一大截。
    """
    target = f"capability:villager:{profession}/{level}"
    if level <= 1:
        return None
    for prev in range(1, level):
        need = f"capability:villager:{profession}/{prev + 1}"
        if need in once_caps:
            continue
        delta = _xp_at(prev + 1) - _xp_at(prev)
        previous = _villager_level_capability(ctx, result, once_caps, profession, prev)
        # 1..prev 级的报价全都能用（升级保留旧报价），所以低等级没刷完的额度
        # 可以直接拿来升这一级，不必等补货。
        offers = _offers_up_to(ctx, profession, prev)
        made = _emit_training_actions(ctx, result, prev, delta, offers, need, previous)
        if not made:
            # 连一条报价都没有（**不是**次数不够——次数不够现在靠跨天补货解决）：
            # 能力造不出来，路线应当因不可达被标出。
            result.uncovered[f"缺升到 {prev + 1} 级的交易报价:{profession}"] += 1
            return None
        once_caps.add(need)
    return target if target in once_caps else None



def _emit_training_actions(
    ctx: CaseContext,
    result: GraphActions,
    prev: int,
    delta_xp: float,
    offers: list[dict],
    capability: str,
    previous: str | None,
) -> int:
    """为「升到 `prev + 1` 级」按每条报价造一条动作，返回造了几条。

    **每条动作独立升完一级**，但允许跨天补货：一条报价每天能成交
    `max_uses × TRADE_RESTOCK_PER_DAY` 次（村民在工作站点每天补货两次），
    不够的部分按整游戏日付等待时间，而不是把几张报价拼成一次（`max_uses`
    是**每次补货**的上限，拼起来等于凭空多一次补货额度）。

    ## 额度是整条链共享的

    升级会保留旧报价，所以一条报价会被好几个等级拿去升级（例如 2 级的
    `emerald_cooked_chicken` 既能把村民送到 3 级，也能送 4、5 级）。额度
    按报价算，**不是按等级算**：一条链上同一报价的成交次数会累加。

    图是串行的（每一级只挂在上一级的 `capability:villager:*` 上），所以
    「这条报价在别的等级用了多少」确实是路径属性；单条动作看不到别人怎么选。
    这里按**最坏预扣**处理：假设该报价在它解锁后的每一个更早等级都用
    「最少必要次数」，先扣掉这些额度，剩下的才归本次调用。

    这一条对 `butcher` / `shepherd` 是**实质性的**：它们的最省材料链在
    2→3、3→4、4→5 三步都用同一条 5 XP 报价（`max_uses=16`，每天 32 次），
    单步看 12 / 16 / 20 都没超，累计 48 次却超了——不扣就会漏掉整整一天。

    保守的方向是有意的：宁可多算一天，也不要让模型给出一条当天做不完、
    却按当天计价的链。

    `gives` 是绿宝石的报价（卖货）记**负**需求：卖出去换来的绿宝石正好
    抵扣这一级的开销。净额为负（赚了）就丢掉——模型不支持负成本，
    多出来的绿宝石算作另外的来源，不计入这里。
    """
    # `source` 带 subject（`profession/level`）而不是笼统的 `level_xp`：升级动作
    # 引用的度量就是该职业该等级的 `trade_offer` 行里的 xp 字段，join 时按
    # `trade_offer:<职业>/<目标等级>` 查得到。
    subject = capability.removeprefix("capability:villager:")
    usable = [
        offer
        for offer in offers
        if isinstance(offer.get("xp"), (int, float))
        and float(offer["xp"]) > 0
        and offer.get("wants")
    ]
    used = 0
    for offer in usable:
        per = float(offer["xp"])
        # 要成交几次才够一级。**不按 `max_uses` 截断**：补货让同一报价每天
        # 刷新，真正的上限是「每天 max_uses × TRADE_RESTOCK_PER_DAY 次」，
        # 超出部分付等待时间。
        trades = int(math.ceil(delta_xp / per - 1e-9))
        if trades <= 0:
            continue
        stock = offer.get("max_uses")
        stock = int(stock) if isinstance(stock, (int, float)) and stock > 0 else trades
        per_day = max(1, stock * gamedata.TRADE_RESTOCK_PER_DAY)
        trade_id = str(offer.get("trade") or "")
        offer_level = _offer_level(trade_id, default=prev)
        # 额度是整个村民共享的：这条报价从解锁那一级起，每个更早等级都会拿它
        # 升级，先按「最少必要次数」预扣。取不到报价等级（没有 trade 字段）时
        # `offer_level` 退成本级，预扣为 0 —— 退化成旧的单步口径。
        prior = 0
        for earlier in range(max(1, offer_level), prev):
            step_xp = _xp_at(earlier + 1) - _xp_at(earlier)
            prior += int(math.ceil(step_xp / per - 1e-9))
        # 天数按「累计成交次数 ÷ 每日额度」算，**不是**「本级次数 ÷ 每日额度」：
        # 前面的等级已经把当天的一部分额度吃掉了。写成 `ceil(prior+per_day)`
        # 这种形式，`prior` 跨过好几个补货周期时也不会低估。
        days = max(1, int(math.ceil((prior + trades) / per_day - 1e-9)))
        # 跨天的那几天要等村民补货，按一个完整游戏日计。
        wait = (days - 1) * gamedata.SECONDS_PER_GAME_DAY
        totals: dict[str, float] = {}
        parts: list[str] = []
        for entry in offer.get("wants") or ():
            name = entry.get("id")
            if not isinstance(name, str):
                continue
            qty = float(entry.get("count", 1)) * trades
            totals[name] = totals.get(name, 0.0) + qty
            parts.append(f"{qty:g}×{_short(name)}")
        gives = offer.get("gives") or {}
        if gives.get("id") == "minecraft:emerald":
            earned = float(gives.get("count", 1)) * trades
            totals["minecraft:emerald"] = totals.get("minecraft:emerald", 0.0) - earned
            parts.append(f"卖出得 {earned:g}×绿宝石")
        requires = [
            # 升级对价是**消耗品**，走 `per_use`——与购买动作 `_trade()` 收对价、
            # 以及 `crops.py` 收种子 / `mobs.py` 收桶的口径一致。
            #
            # 写成 `once` 会被 `plan/whole.py::dedupe_once_costs` 按物品名去重：
            # 一条链上 4 级升级各要一批绿宝石（8 / 10 / 8 / 12），后两批会被
            # 前面同名那批「认领」而记 0，少算一半材料。`once` 的语义是
            # 「同一把镐 / 同一趟村庄只付一次」，材料不共享，不能占这个便宜。
            Requirement(name, qty, MODE_PER_USE)
            for name, qty in totals.items()
            if qty > 1e-9
        ]
        if previous:
            # 上一级村民是**按调用消耗**的：一次 `train` 只养一个村民，养 N 个
            # 就要 N 份上一级。写成 `once` 会按同名共享只付 1 份上一级——养 2 个
            # 到 3 级只算 1 份 2 级成本。`per_use` 会让 `_Source.offer` 按
            # `qty × calls` 递归缩放，而村庄行程等真共享的 `once` 仍只付一次。
            requires.append(Requirement(previous, 1.0, MODE_PER_USE))
        result.emit(
            Action(
                action_id=f"train:{prev + 1}:{_short(trade_id)}",
                item=capability,
                cost=seconds(gamedata.TRADE_SECONDS) + wait,
                yields={capability: 1.0},
                requires=tuple(requires),
                label=(
                    f"把村民养到 {prev + 1} 级：用 {offer_level} 级报价成交 {trades} 次"
                    f"（每次 {per:g} 经验，需 {delta_xp:g}）"
                    + (f"；{' + '.join(parts)}" if parts else "")
                    + (
                        f"；该报价前几级已占用 {prior}/{per_day} 次额度"
                        if prior
                        else ""
                    )
                    + (f"；等 {days - 1} 天补货（每天 {per_day} 次）" if days > 1 else "")
                ),
                source=f"trade_offer:{subject}",
            )
        )
        used += 1
    return used



def _conditional_enchant_probability(
    offer: dict,
    catalog: object,
    enchant_id: str,
    *,
    level: int | None = None,
) -> float:
    """交易报价的附魔随机规则里，抽到指定附魔（及等级）的概率。

    结构取自 RA `facts/trade.jsonl` 的 `conditional.given_item_modifier`：
    附魔书交易是 `enchant_randomly`（`only_compatible=false`、`options=#minecraft:tradeable`），
    少数是 `set_enchantments` 固定附魔或 `enchant_with_levels`。

    `level` 给定表示要求精确等级：`enchant_randomly` 在 `1..maxLevel` 均匀抽等级，
    所以概率再乘 `1/maxLevel`；`set_enchantments` 比较固定等级。
    `enchant_with_levels` 暂不支持精确等级筛选（只返回该附魔出现的概率）。
    """
    if catalog is None:
        return 0.0
    conditional = offer.get("conditional")
    if not isinstance(conditional, dict):
        return 0.0
    modifiers = conditional.get("given_item_modifier")
    if not isinstance(modifiers, list):
        return 0.0
    item_id = str((offer.get("gives") or {}).get("id") or "")
    for modifier in modifiers:
        if not isinstance(modifier, dict):
            continue
        kind = str(modifier.get("type") or modifier.get("function") or "")
        if kind.endswith("enchant_randomly"):
            probs = catalog.random_enchantment_probabilities(
                options=modifier.get("options"),
                item_id=item_id,
                is_book=True,
                only_compatible=bool(modifier.get("only_compatible", True)),
            )
            probability = float(probs.get(enchant_id, 0.0))
            if probability > 0.0 and level is not None:
                max_level = int(getattr(catalog, "max_level", lambda _e: 1)(enchant_id))
                probability /= max(1, max_level)
            return probability
        if kind.endswith("set_enchantments"):
            ench = modifier.get("enchantments")
            if isinstance(ench, dict) and enchant_id in ench:
                if level is None:
                    return 1.0
                fixed = ench.get(enchant_id)
                if isinstance(fixed, (int, float)) and int(fixed) == int(level):
                    return 1.0
                return 0.0
        if kind.endswith("enchant_with_levels"):
            sampler = _enchantments.levels_sampler(modifier.get("levels"))
            if sampler is None:
                continue
            _, probs = catalog.select_distribution(
                item_id="minecraft:book",
                cost=sampler,
                is_book=True,
                options=modifier.get("options"),
                trials=_enchantments.DEFAULT_TRIALS,
                key=f"trade:{modifier.get('levels')!r}",
            )
            return float(probs.get(enchant_id, 0.0))
    return 0.0


def _offer_price_model_expected(
    offer: dict,
    catalog: object,
    *,
    enchant_id: str | None = None,
    level: int | None = None,
) -> float | None:
    """交易报价的 `price_model` 期望绿宝石价。

    - `enchant_id` 给定：一本「指定附魔书」（可选 `level`）的期望单价
      （精准采集 1 级 → 12）；
    - `enchant_id` 不给：一本随机附魔书的平均价（26.3 `#minecraft:tradeable`
      平均 ~21.2，而不是 RA `wants` 区间 5–64 的中点 35）。
    """
    if catalog is None:
        return None
    price_model = offer.get("price_model")
    if not isinstance(price_model, dict):
        return None
    if enchant_id is not None:
        method = getattr(catalog, "expected_enchant_price", None)
        if method is None:
            return None
        try:
            return method(price_model, enchant_id, level=level)
        except Exception:
            return None
    options = (
        _enchantments.conditional_enchanted_options(offer.get("conditional"))
        or "#minecraft:tradeable"
    )
    method = getattr(catalog, "expected_random_book_price", None)
    if method is None:
        return None
    try:
        return method(price_model, options=options)
    except Exception:
        return None


def _lectern_break_seconds(ctx: CaseContext) -> float:
    """拆一个讲台（图书管理员工作站点）的时间。"""
    return mining_facts.break_seconds(
        "minecraft:lectern", pack=ctx.pack_version(), fallback="stone"
    )


def _lectern_reroll_seconds(ctx: CaseContext, placements: float) -> float:
    """重抽 `placements` 次讲台报价的拆放耗时：每次放下 + 除第一次外每次拆掉。"""
    placements = max(1.0, float(placements))
    return (
        placements * gamedata.PLACE_SECONDS
        + max(0.0, placements - 1.0) * _lectern_break_seconds(ctx)
    )


def emit_enchanted_book_trade_sources(
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    *,
    enchant_id: str,
    target_level: int | None = None,
) -> int:
    """任意指定附魔书的「拆放讲台重抽 1 级报价」代价（通用算法）。

    未交易过的 1 级图书管理员拆掉工作站点再放回会重抽全部报价；直到 1 级报价池
    里的附魔书交易本身就是目标附魔（及目标等级）。通用参数：
    - `enchant_id`：目标附魔 ID；
    - `target_level`：精确等级（`None` 表示任意等级）。

    每次放下的概率 = `槽位数/池大小 × 该报价抽到目标附魔（及等级）的概率`；
    期望放置次数 = `1 / 概率`，拆放耗时按「放下 + 除第一次外拆掉讲台」计。
    命中后只需买 1 本，绿宝石价用 `price_model` 按目标附魔（等级）算。

    不建「反复买随机附魔书直到抽到目标」的路线：期望 `1 / 概率` 本 × 随机书均价，
    且要消耗村民库存，被讲台重抽路线完克。

    村庄到达、讲台都是一次性的（`once`），与其它路线共用同一套去重。
    目前只有精准采集通过 `emit_silk_book_trade_sources` 调用本函数。
    """
    capability = _enchantments.enchanted_book_capability(enchant_id, target_level)
    if capability in once_caps:
        return 0
    once_caps.add(capability)
    catalog = _enchantments.load(ctx.pack_version())
    made = 0
    for row in ctx.store.of_type("trade_offer"):
        subject = row.subject or ""
        profession = subject.split(":")[-1].split("/")[0]
        level = _trade_level(subject)
        if profession != "librarian" or level != 1:
            continue
        offers = [
            offer
            for offer in (row.value.get("offers") or ())
            if isinstance(offer, dict)
        ]
        pool_size = len(
            {str(offer.get("trade") or i) for i, offer in enumerate(offers)}
        )
        if pool_size <= 0:
            continue
        cap = _ensure_capability(
            ctx, result, once_caps, "minecraft:villages", route="surface"
        )
        if cap is None:
            continue
        slot_probability = min(1.0, gamedata.VILLAGER_TRADE_SLOTS / float(pool_size))
        for offer in offers:
            gives = offer.get("gives") or {}
            if gives.get("id") not in ("minecraft:enchanted_book", "minecraft:book"):
                continue
            probability = _conditional_enchant_probability(
                offer, catalog, enchant_id, level=target_level
            )
            if probability <= 0.0:
                continue
            entries = _want_entries(offer.get("wants")) + _want_entries(
                offer.get("additional_wants")
            )
            wants = [
                (str(entry["id"]), float(entry["count"]))
                for entry in entries
                if isinstance(entry.get("id"), str)
                and float(entry.get("count") or 0.0) > 0.0
            ]
            if not wants:
                continue
            per_roll = slot_probability * probability
            if per_roll <= 0.0:
                continue
            placements = 1.0 / per_roll
            price_per_book = _offer_price_model_expected(
                offer, catalog, enchant_id=enchant_id, level=target_level
            )
            requires: list[Requirement] = []
            for name, qty in wants:
                unit = qty
                if name == "minecraft:emerald" and price_per_book is not None:
                    unit = price_per_book
                requires.append(Requirement(name, unit, MODE_PER_USE))
            requires.append(Requirement(cap, 1.0, MODE_ONCE))
            if result.visit is not None:
                result.visit("minecraft:lectern", 0)
            requires.append(Requirement("minecraft:lectern", 1.0, MODE_ONCE))
            reroll_time = _lectern_reroll_seconds(ctx, placements)
            trade_id = str(offer.get("trade") or "")
            enchant_name = _short(enchant_id) + (
                f" {target_level}" if target_level is not None else ""
            )
            suffix = (
                f":book_reroll:{_short(enchant_id)}"
                + (f"@{target_level}" if target_level is not None else "")
            )
            result.emit(
                Action(
                    action_id=f"trade:{_short(subject)}:{_short(trade_id)}{suffix}",
                    item=capability,
                    cost=seconds(reroll_time),
                    yields={capability: 1.0},
                    requires=tuple(requires),
                    label=(
                        f"在村庄拆放讲台重抽 1 级图书管理员报价，直到刷出"
                        f"带{enchant_name}的附魔书"
                        f"（每次放下概率 {per_roll:.2%}，期望 {placements:.0f} 次；"
                        f"拆放 {reroll_time:.0f}s，再买 1 本"
                        + (
                            f"约 {price_per_book:.0f} 绿宝石"
                            if price_per_book is not None
                            else ""
                        )
                        + " + 1 书）"
                    ),
                    source=f"trade_offer:{subject}",
                )
            )
            made += 1
    return made


def emit_silk_book_trade_sources(
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
) -> int:
    """当前唯一消费者：精准采集附魔书的讲台重抽来源（委托通用算法）。"""
    return emit_enchanted_book_trade_sources(
        ctx,
        result,
        once_caps,
        enchant_id=_enchantments.SILK_TOUCH_ID,
    )


# `minecraft:smith` 不是独立职业，而是 toolsmith / weaponsmith 的公共报价集——
# 上游按注册表路径把 `villager_trade/smith/1/coal_emerald.json` 记成 `smith/1`，
# 而 `trade_offer` 里只有 `toolsmith/1` 与 `weaponsmith/1`（内容一致）。
# 不展开就永远匹配不到，会被误记成「报价里没有该物品」。
TRADE_ALIASES: dict[str, tuple[str, ...]] = {
    "smith": ("toolsmith", "weaponsmith"),
}



def _trade_candidates(subject: str) -> list[str]:
    """一个报价 subject 的全部可能写法，按优先级排列。

    上游有的写 `cleric/1`，有的写 `minecraft:cleric/1`；别名职业要展开成真实职业。
    """
    base: list[str] = [subject]
    if not subject.startswith("minecraft:"):
        base.insert(0, f"minecraft:{subject}")
    out: list[str] = []
    for name in base:
        namespace, _, rest = name.partition(":")
        profession, sep, level = rest.partition("/")
        alias = TRADE_ALIASES.get(profession)
        if alias and sep:
            out.extend(f"{namespace}:{real}/{level}" for real in alias)
        out.append(name)
    return list(dict.fromkeys(out))



def _offers_for(ctx: CaseContext, subject: str, item: str) -> list[dict]:
    """某职业/等级里所有「给这个物品」的报价。"""
    for row in ctx.store.of("trade_offer", subject):
        offers = row.value.get("offers") or ()
        return [
            entry
            for entry in offers
            if isinstance(entry, dict) and entry.get("gives", {}).get("id") == item
        ]
    return []
