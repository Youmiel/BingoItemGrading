"""实体来源：击杀、剪毛、交互，以及刷怪权重与袭击。"""

from __future__ import annotations

from bingo_grading import gamedata, structure_spawners
from bingo_grading.case.context import CaseContext
from bingo_grading.case.context.model import FISH_WATER_BIOMES
from bingo_grading.case.sources import seconds
from bingo_grading.plan import Action, Requirement
from bingo_grading.plan.actions import MODE_ONCE, MODE_PER_USE
from bingo_grading.sources import constructs as _constructs
from bingo_grading.sources import index as source_index

from .capabilities import (
    _ensure_access,
    _ensure_biome_travel,
    _ensure_capability,
    access_capability,
)
from .common import _node_table, _short, cost_cv
from .graph import GraphActions




def _shear(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    pack: str,
    once_caps: set[str],
) -> Action | None:
    """剪羊毛：找到羊、拿剪刀剪一次。

    与「打死它」是两条不同的路：羊活着能反复剪，掉落表是 `shear` 触发而不是
    `kill`。`loot_expectation` 里已经按 trigger 存了期望（白羊毛 2.0/次），
    所以不用自己算概率。

    剪刀是 `once`：一把用到底，不消耗。
    """
    subject = record.subject
    mob = subject.split("/")[0]
    found = ctx.mob_search_cost(mob)
    if found is None:
        result.uncovered[f"缺生物密度({_short(mob)}):{record.item}"] += 1
        return None
    got = ctx.yield_per_trigger(
        source_type="shear",
        subject=subject,
        item=record.item,
        condition=record.yield_condition or "",
    )
    if got is None or got.value <= 0:
        result.uncovered[f"缺剪毛期望:{subject}"] += 1
        return None
    travel, density = found
    result.bundle.record(f"mob:{mob}", density)
    result.visit("minecraft:shears", 0)
    return Action(
        action_id=f"shear:{_short(record.item)}:{_short(mob)}",
        item=record.item,
        cost=travel.value + seconds(gamedata.SHEAR_SECONDS),
        yields={record.item: got.value},
        requires=(Requirement("minecraft:shears", 1.0, MODE_ONCE),),
        label=(
            f"找到一只 {_short(mob)} 剪一次毛：每次 {got.value:g} 个"
            f"（搜索 {travel.value:.2f} TU + 剪 {gamedata.SHEAR_SECONDS:g}s）"
        ),
        source=f"loot_expectation:{subject}",
        # 不传 condition：剪毛行按 `tools=present` 存，`yield_condition` 是空串时
        # 归一化之后反而对不上。查不到就是 0，不猜。
        yield_cv=cost_cv(ctx, subject, record.item, got.value),
    )



def _mob_interact(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
) -> Action | None:
    """拿容器对生物用一下：挤奶。来自 `bridge/entity_behaviour`。

    这不是击杀也不是「用桶舀」：生物活着、容器被消耗成结果物品。
    前置从 `notes` 里读（`item:minecraft:bucket`），不写死。
    """
    subject = record.subject
    containers = [
        note.split(":", 1)[1]
        for note in record.notes or ()
        if note.startswith("item:")
    ]
    if subject.startswith("bridge:"):
        # 取蜜：蜂巢的区块密度 → 搜索距离，玻璃瓶对蜂巢。
        #
        # **只对这一类走方块交互**。`bridge/entity_behaviour` 里还有
        # `filled_map`（制图师给地图）、`written_book`（书与笔）、
        # `player_head`（玩家头颅，根本不是交互）——它们共用
        # `bridge:behaviour:<name>:0` 这个 subject 形状，早先一律转去取蜜，
        # 于是「玩家头颅」被算成「找蜂巢取一瓶蜂蜜」3.10 TU。
        if "honey" in subject or "beehive" in subject:
            return _block_interact(record, ctx, result, containers)
        result.uncovered[f"未建模的行为:{subject}"] += 1
        return None
    found = ctx.mob_search_cost(subject)
    if found is None:
        result.uncovered[f"缺生物密度({_short(subject)}):{record.item}"] += 1
        return None
    travel, density = found
    result.bundle.record(f"mob:{subject}", density)
    requires: list[Requirement] = []
    for name in containers:
        result.visit(name, 0)
        # 桶被消耗成奶桶，所以是 per_use 而不是 once。
        requires.append(Requirement(name, 1.0, MODE_PER_USE))
    return Action(
        action_id=f"interact:{_short(record.item)}:{_short(subject)}",
        item=record.item,
        cost=travel.value + seconds(gamedata.MILK_SECONDS),
        yields={record.item: 1.0},
        requires=tuple(requires),
        label=(
            f"找到一只 {_short(subject)} 用{_short(containers[0]) if containers else '容器'}"
            f"取一次（搜索 {travel.value:.2f} TU + {gamedata.MILK_SECONDS:g}s）"
        ),
        source="bridge/entity_behaviour",
    )



def _block_interact(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    containers: list[str],
) -> Action | None:
    """对**方块**用容器：取蜜（玻璃瓶对蜂巢）。

    `bridge:behaviour:honey_bottle_from_beehive` 的 `notes` 里写的是
    `item:minecraft:beehive`——那是玩家合成的蜂巢，而自然生成的是 `bee_nest`。
    两者都能取蜜，按密度更高的那个找：自然蜂巢才是玩家真正会去找的。
    """
    candidates = ("minecraft:bee_nest", "minecraft:beehive")
    best: tuple[float, str, str] | None = None
    for block in candidates:
        got = ctx.block_search_cost(block)
        if got is None:
            continue
        if best is None or got[0].value < best[0]:
            best = (got[0].value, got[1], block)
    if best is None:
        result.uncovered[f"缺方块密度（交互）:{record.subject}"] += 1
        return None
    cost, detail, block = best
    requires: list[Requirement] = []
    for name in containers:
        if name == "minecraft:beehive":
            continue  # 那是目标方块，不是要付出的工具
        result.visit(name, 0)
        # 玻璃瓶被消耗成蜂蜜瓶。
        requires.append(Requirement(name, 1.0, MODE_PER_USE))
    return Action(
        action_id=f"interact:{_short(record.item)}:{_short(block)}",
        item=record.item,
        cost=cost + seconds(gamedata.HONEY_SECONDS),
        yields={record.item: 1.0},
        requires=tuple(requires),
        label=(
            f"找到一处 {_short(block)} 取一瓶蜂蜜"
            f"（{detail} + 取 {gamedata.HONEY_SECONDS:g}s）"
        ),
        source="bridge/entity_behaviour",
    )



def _biome_mob_weighted(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    mob: str,
    per_kill: float,
) -> int:
    """群系自然刷怪：到那个群系、等它刷出来、打死。

    这是**结构类与事件类之外的退路**：`ghast` 不在任何结构里，只在
    `biome:minecraft:nether_wastes` 之类的地方有权重。做法与结构权重一致
    （`w / W` 是刷到它的机率，平均打死 `W / w` 只），
    差别只在「等一只」的周期来自 `gamedata.NATURAL_SPAWN_SECONDS`。

    **这是全仓唯一一处靠拍的时间常量**，所以只在没有结构/事件来源时才用：
    `_structure_mob_placed` → `_structure_mob_weighted` → `_raid_mob` → 这里。
    """
    made = 0
    # 等一只的周期与击杀并行：等待计时不会因为你在打怪而暂停，
    # 所以整只耗时是两者的**大者**，不是和。
    cycle = seconds(max(gamedata.NATURAL_SPAWN_SECONDS, gamedata.KILL_SECONDS))
    for biome, weight, total, category in ctx.biome_spawn_weights(mob):
        # 路费挂成 `once`：到了群系就一直在那儿等，不是每只都重新走过去。
        cap = _ensure_biome_travel(ctx, result, once_caps, biome)
        if cap is None:
            continue
        requires: list[Requirement] = list(_smelt_requirement(record, result))
        requires.append(Requirement(cap, 1.0, MODE_ONCE))
        share = weight / total
        kills = max(1.0, round(1.0 / share, 2))
        cost = kills * cycle
        # 打死 `kills` 只里只有**一只**是目标生物，所以产出是 `per_kill`，
        # 不是 `kills × per_kill`（后者等于假设每只都掉，把单价压低了 1/share 倍）。
        yields = per_kill
        action = Action(
            action_id=f"roam:{_short(record.item)}:{_short(mob)}:{_short(biome)}",
            item=record.item,
            cost=cost,
            yields={record.item: yields},
            requires=tuple(requires),
            label=(
                f"在 {_short(biome)} 等 {_short(mob)} 刷出来"
                f"（占 {category or '同类'} 权重 {share * 100:.0f}%，"
                f"平均打死 {kills:.1f} 只才出 1 只；"
                f"{kills * max(gamedata.NATURAL_SPAWN_SECONDS, gamedata.KILL_SECONDS):g}s/只"
                f"（等待与击杀取大者）），"
                f"这只掉 {per_kill:g} 个"
            ),
            source=f"mob_spawn:{mob}",
        )
        result.emit(action)
        made += 1
    return made



def _per_kill(record: source_index.SourceRecord) -> float:
    """打死一只给多少个目标物品。

    优先用战利品表算出来的期望（`loot_expectation`）；数据层没有时退到
    `gamedata.PROBABILITY_ROWS` 登记的「触发一次掉 1 个的概率」——对 `mob_drop`
    来说两者是同一个量。

    走第二条路的是**装备掉落**：MC 1.21 起「手持/穿戴的装备在死亡时掉落」
    从战利品表移进了实体类的 `dropCustomDeathLoot`，`entities/<mob>.json`
    里只剩独立掉落池。上游只能给出「哪个槽位的装备会掉」（`drops_source`
    的 `meta.slot`），概率拿不到，所以三叉戟这类只能登记。
    """
    for value in (record.yield_per_trigger, record.probability):
        if value is not None and value > 0:
            return float(value)
    return 0.0


def _is_smelt_drop(record: source_index.SourceRecord) -> bool:
    """是否为「生物着火时被击杀 → 掉落熟食」的 `:smelt` 变体记录。"""
    tail = (record.rule_ref or "").rsplit("#", 1)[-1]
    return ":smelt" in tail


def _smelt_raw_item(ctx: CaseContext, item: str, pack: str | None) -> str | None:
    """熟食对应的生食材：通过配方转换反查（`cooked_beef` → `beef`）。"""
    conversions, _layer = ctx.recipe_conversions(item, pack=pack)
    for conversion in conversions:
        serializer = getattr(conversion, "serializer", "")
        if serializer not in (
            "minecraft:smelting",
            "minecraft:blasting",
            "minecraft:campfire_cooking",
            "minecraft:smoking",
        ):
            continue
        for raw, qty in conversion.inputs:
            if qty > 0:
                return raw
    return None


def _smelt_per_kill(
    record: source_index.SourceRecord, ctx: CaseContext, pack: str | None
) -> float:
    """熟食变体沿用生食材的击杀期望（概率与数量相同，只是击杀时着火）。"""
    raw = _smelt_raw_item(ctx, record.item, pack)
    if raw is None:
        return 0.0
    subject = record.stat_subject or record.subject
    if "/" in subject:
        subject = f"minecraft:{subject.rpartition('/')[2]}"
    got = ctx.yield_per_trigger(
        source_type="mob_drop", subject=subject, item=raw
    )
    if got is None or got.value <= 0:
        return 0.0
    return got.value


def _smelt_requirement(
    record: source_index.SourceRecord, result: GraphActions
) -> tuple[Requirement, ...]:
    """`:smelt` 变体的工具：打火石（点燃生物，击杀时直接掉熟食）。"""
    if not _is_smelt_drop(record):
        return ()
    tool = _constructs.FLINT_AND_STEEL
    if result.visit is not None:
        result.visit(tool, 0)
    return (Requirement(tool, 1.0, MODE_ONCE),)



# 这些物品的掉落表条目由 `damage_source_properties` 保护；对应“普通击杀”场景
# 不成立，但各自有可玩的特殊场景。`yield_for` 修掉恒真条件后这些表不再给出
# 期望，所以这里显式登记可建模的那几条；其余（闪电苦力怕头颅等）标记未建模。
_FROGLIGHT_FROG_VARIANTS: dict[str, str] = {
    "minecraft:ochre_froglight": "temperate",
    "minecraft:pearlescent_froglight": "warm",
    "minecraft:verdant_froglight": "cold",
}

# 仍可由普通击杀目标达成的特殊掉落（按表条目手工保留）：
# 嘎斯特的唱片需要玩家把火球反弹回去，但不需要额外物品/天气，按原路线计。
SPECIAL_MOB_YIELDS: dict[tuple[str, str], float] = {
    ("minecraft:ghast", "minecraft:music_disc_tears"): 1.0,
}


def _effective_per_kill(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    pack: str | None,
) -> float:
    """一次击杀的掉落期望：掉落表 → `:smelt` 生食材 → 手工登记的特殊掉落。"""
    per_kill = _per_kill(record)
    if per_kill <= 0 and _is_smelt_drop(record):
        per_kill = _smelt_per_kill(record, ctx, pack)
    if per_kill <= 0:
        per_kill = SPECIAL_MOB_YIELDS.get(
            (record.stat_subject or record.subject, record.item), 0.0
        )
    return per_kill


def _froglight_drop(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
) -> None:
    """蛙明灯：带对应变种的青蛙到岩浆怪旁让它吃，掉 1 个蛙明灯。

    掉落表里这是 `damage_source_properties(source_entity=frog[,\'variant\'])`；
    没有青蛙时普通击杀不成立。前置用蝌蚪桶（可舀）养一只对应青蛙，成长
    `TADPOLE_GROW_SECONDS` 放一次性 `overhead`；岩浆怪用下界结构的刷怪笼，
    `mob_spawner` 无限刷，只等 `SPAWNER_SECONDS_PER_MOB`。
    """
    item = record.item
    variant = _FROGLIGHT_FROG_VARIANTS.get(item, "temperate")
    if result.visit is not None:
        result.visit("minecraft:tadpole_bucket", 0)
    cap = _ensure_capability(
        ctx,
        result,
        once_caps,
        "minecraft:nether_complexes",
        route="",
        variants=ctx.structure_mob_variants(
            "minecraft:magma_cube", "minecraft:nether_complexes", "mob_spawner"
        ),
    )
    if cap is None:
        return
    requires: list[Requirement] = [
        Requirement("minecraft:tadpole_bucket", 1.0, MODE_ONCE),
        Requirement(cap, 1.0, MODE_ONCE),
    ]
    waiting = seconds(max(gamedata.SPAWNER_SECONDS_PER_MOB, gamedata.KILL_SECONDS))
    result.emit(
        Action(
            action_id=f"special:{_short(item)}:frog:magma_cube",
            item=item,
            cost=waiting,
            yields={item: 1.0},
            requires=tuple(requires),
            overhead=(("frog:grow", seconds(gamedata.TADPOLE_GROW_SECONDS)),),
            label=(
                f"带一只 {variant} 变种青蛙到下界岩浆怪旁："
                f"养蝌蚪 {gamedata.TADPOLE_GROW_SECONDS / 60:g} 分钟，"
                f"青蛙吃掉一只小岩浆怪掉 1 个 {_short(item)}"
                f"（等一只岩浆怪 {gamedata.SPAWNER_SECONDS_PER_MOB:.1f}s）"
            ),
            source="mob_drop:damage_source_properties:frog",
        )
    )


def _unmodeled_charged_creeper_drop(
    record: source_index.SourceRecord,
    result: GraphActions,
) -> None:
    """闪电苦力怕头颅：按既定口径不建模，只留下不可达动作与缺口记录。

    以前这里把 `charged_creeper/<mob>` 剥成普通 mob，生成了 `roam:` /
    `spawner:` 等普通击杀动作，等于宣称任何苦力怕/骷髅都会掉头。保留一个
    缺前置能力的 `special:` 动作让动作覆盖不静默消失，但求解器判不可达。
    """
    result.uncovered[f"特殊掉落未建模(闪电苦力怕):{record.item}"] += 1
    result.emit(
        Action(
            action_id=f"special:unmodeled:{_short(record.item)}",
            item=record.item,
            cost=1.0,
            yields={record.item: 1.0},
            requires=(
                Requirement("capability:charged_creeper", 1.0, MODE_ONCE),
            ),
            label="闪电苦力怕炸死才掉该头颅；天气事件链未建模",
            source="mob_drop:charged_creeper_unmodeled",
        )
    )


# 1.21 之前没有 `charged_creeper/*` 表，这几种头颅的掉落写在各生物类的 `dropCustomDeathLoot`
# 里，前提同样是被闪电苦力怕炸死。
LEGACY_CHARGED_HEADS = frozenset(
    {"minecraft:creeper_head", "minecraft:skeleton_skull", "minecraft:zombie_head"}
)


# 1.20.5 之前鳞甲叫 `scute`，掉落写在 `Turtle` 类里，没有 `gameplay/turtle_grow` 这张表。
LEGACY_SCUTE = "minecraft:scute"


def _legacy_scute(record: source_index.SourceRecord, result: GraphActions) -> None:
    """旧版鳞甲：不是打海龟掉的，是小海龟长大时蜕的 1 个，与 `turtle_scute` 同一口径。"""
    node = _node_table("minecraft:gameplay/turtle_grow")
    if result.visit is not None:
        for name, _qty in node.per_use:
            result.visit(name, 1)
    result.emit(
        Action(
            action_id=f"{node.action_prefix}:{_short(record.item)}:turtle_grow",
            item=record.item,
            cost=seconds(node.seconds),
            yields={record.item: 1.0},
            requires=tuple(Requirement(name, qty, MODE_PER_USE) for name, qty in node.per_use),
            overhead=((f"wait:{node.action_prefix}:turtle_grow", seconds(node.wait_once)),),
            label=f"{node.note}；一起等 {node.wait_once / 60:.0f} 分钟，只等一次",
            source="game_rule:turtle_grow",
        )
    )


def _mob(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    pack: str,
    once_caps: set[str],
) -> Action | None:
    """生物掉落：找到一只、打死、拿走它的掉落。"""
    if record.subject.startswith("minecraft:charged_creeper/") or (
        record.family == "code/death_drops" and record.item in LEGACY_CHARGED_HEADS
    ):
        _unmodeled_charged_creeper_drop(record, result)
        return None
    if record.item in _FROGLIGHT_FROG_VARIANTS:
        _froglight_drop(record, ctx, result, once_caps)
        return None
    if record.family == "code/mob_buckets":
        # 「用桶舀」不是「打死」：掉落表里没有、也不需要掉落期望。
        # 两条来源**并列竞争**，不做优先级（与 `_block` 的四条模型一致）：
        #
        # - 群系刷怪：美西鰭/硫磺立方在 `lush_caves`/`sulfur_caves` 有刷怪权重，
        #   和普通怪一样周期刷新，只是收获方式改成舀；
        # - 走到最近水域舀一条：普通鱼（鳕鱼/鲑鱼/河豚）就是这样拿的。
        #
        # 两条各自会自己判「适不适用」（`_mob_bucket` 会拒绝不在任何地表水域
        # 刷的生物），所以这里直接两边都造，让引擎挑便宜的。
        mob = record.stat_subject or record.subject
        made = _bucket_mob_weighted(record, ctx, result, once_caps, mob)
        # `_mob_bucket()` 返回动作而不自己 emit（它原来是被 `_from_record` 直接
        # 返回给上层的），所以这里要显式发出去，否则那条路线的动作会凭空消失。
        scoop = _mob_bucket(record, ctx, result)
        if scoop is not None:
            result.emit(scoop)
            made += 1
        if not made:
            result.uncovered[f"缺生物密度({_short(mob)}):{record.item}"] += 1
        return None
    if record.family == "bridge/entity_behaviour":
        # 挤奶/取蜜：容器对生物或方块用一下，不是击杀。
        return _mob_interact(record, ctx, result)
    if record.item == LEGACY_SCUTE:
        _legacy_scute(record, result)
        return None
    per_kill = _effective_per_kill(record, ctx, pack)
    if per_kill <= 0:
        result.uncovered[f"缺每次掉落期望({_short(record.subject)}):{record.item}"] += 1
        return None
    lookup = record.stat_subject or record.subject
    found = ctx.mob_search_cost(lookup)
    if found is None:
        # 冇敌生物没有自然密度数据（依赖玩家活动，C17 已判定不可测），
        # 但「哪个结构有它的刷怪笼」是结构事实，走那条路。
        return _structure_mob(record, ctx, result, once_caps, lookup, pack)
    travel, density = found
    result.bundle.record(f"mob:{lookup}", density)
    # `loot_expectation` 的 `kill` 行用裸实体 ID（`minecraft:blaze`），而
    # `record.subject` 是表路径（`minecraft:entities/blaze`），直接查一定落空。
    loot_subject = record.stat_subject or record.subject
    if "/" in loot_subject:
        loot_subject = f"minecraft:{loot_subject.rpartition('/')[2]}"
    return Action(
        action_id=f"kill:{_short(record.item)}:{_short(lookup)}",
        item=record.item,
        cost=travel.value + seconds(gamedata.KILL_SECONDS),
        yields={record.item: float(per_kill)},
        requires=_smelt_requirement(record, result),
        label=(
            f"找到并打死一只 {_short(lookup)}：搜索 {travel.value:.2f} TU"
            f"（{density.detail}）+ 击杀 {gamedata.KILL_SECONDS:g}s，"
            f"每次给 {per_kill:g} 个"
        ),
        source="mob_density+loot_expectation",
        # 稀有掉落（凋灵骷髅头 2.5%）的 `per_trigger_cv` 能到 6 以上，
        # 不接方差的话这类来源的尾巴完全看不见。
        yield_cv=cost_cv(ctx, loot_subject, record.item, per_kill),
    )



def _bucket_mob_weighted(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    mob: str,
) -> int:
    """用桶舀**周期刷怪**的生物：繁茂洞穴的美西鰭、硫磺洞穴的硫磺立方。

    它们与普通怪一样按群系刷怪表周期性刷新（`mob_spawn` 里的 `biome:` holder + 权重），
    所以「等一只」的时长与 `_biome_mob_weighted` 同一口径；差别只在收获方式——
    不用打死，拿桶舀一下就行（`SCOOP_SECONDS`）。

    与 `_mob_bucket`（走到最近地表水域舀鱼）是**并列候选**：
    哪里便宜由数据决定，不在这里判先后。
    """
    made = 0
    cycle = seconds(gamedata.NATURAL_SPAWN_SECONDS + gamedata.SCOOP_SECONDS)
    for biome, weight, total, category in ctx.biome_spawn_weights(mob):
        cap = _ensure_biome_travel(ctx, result, once_caps, biome)
        if cap is None:
            continue
        requires: list[Requirement] = [Requirement(cap, 1.0, MODE_ONCE)]
        result.visit("minecraft:bucket", 0)
        requires.append(Requirement("minecraft:bucket", 1.0, MODE_PER_USE))
        share = weight / total
        tries = max(1.0, round(1.0 / share, 2))
        cost = tries * cycle
        result.emit(
            Action(
                action_id=f"scoop_spawn:{_short(record.item)}:{_short(mob)}:{_short(biome)}",
                item=record.item,
                cost=cost,
                yields={record.item: 1.0},
                requires=tuple(requires),
                label=(
                    f"在 {_short(biome)} 等 {_short(mob)} 刷出来再舀："
                    f"占{category or '同类'}权重 {share * 100:.0f}%"
                    f"（平均等 {tries:.1f} 只 = {tries * gamedata.NATURAL_SPAWN_SECONDS:g}s）"
                    f" + 舀 {tries * gamedata.SCOOP_SECONDS:g}s"
                ),
                source=f"mob_spawn:{mob}+code/mob_buckets",
            )
        )
        made += 1
    return made


def _mob_bucket(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
) -> Action | None:
    """用桶舀水生生物：`cod` → `cod_bucket` 这类，来自 `code/mob_buckets`。

    和「打死」不是一回事：战利品表里**没有**这个条目（`loot_expectation` 里
    `minecraft:cod` 的 `expected` 是空的），它来自 `Items.java` 的注册。
    所以不能按掉落期望算，也不能因为「缺每次掉落期望」就把整条路线判掉——
    鱼桶在此之前只能靠「跟渔夫买」，那是把「捞一条鱼」估成了「跑一趟村庄」。

    成本 = 走到最近水域 + 舀一次；前置是**空桶**（被消耗，变成鱼桶）。
    鱼类没有 `mob_density`（C17 撤回后不再采生物密度），所以「水里有没有鱼」
    按「水域到处都有」处理，只把「走到水边」计入。
    """
    mob = record.stat_subject or record.subject
    # 「走到最近地表水域舀一条」只对**真的在地表水里刷**的生物成立。
    # 美西鰭只在繁茂洞穴、硫磺立方只在硫磺洞穴，地表水里根本没有它们——
    # 这条并列候选对它们不成立（由 `_bucket_mob_weighted` 出价）。
    habitats = {biome for biome, *_rest in ctx.biome_spawn_weights(mob)}
    if habitats and not (habitats & FISH_WATER_BIOMES):
        result.uncovered[f"不在地表水域刷:{mob}"] += 1
        return None
    water = ctx.water_search_cost(record.biomes)
    if water is None:
        # 美西螈、硫磺方块生活在洞穴水体里，表面积的占比法算不出「怎么下去」。
        result.uncovered[f"缺洞穴水体定位（抓生物）:{mob}"] += 1
        return None
    travel, biome = water
    result.visit("minecraft:bucket", 0)
    return Action(
        action_id=f"scoop:{_short(record.item)}:{_short(mob)}",
        item=record.item,
        cost=travel.value + seconds(gamedata.SCOOP_SECONDS),
        yields={record.item: 1.0},
        requires=(Requirement("minecraft:bucket", 1.0, MODE_PER_USE),),
        label=(
            f"拿空桶舀一只 {_short(mob)}：{travel.detail}，"
            f"舀 {gamedata.SCOOP_SECONDS:g}s（水里鱼不稀，不计找鱼）"
        ),
        source="code/mob_buckets",
    )



def _structure_mob(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    mob: str,
    pack: str | None = None,
) -> Action | None:
    """结构里的生物：两种来源，成本模型不同。

    - **普通刷怪笼**（`mob_spawner`）：无限刷，在那儿等着就行。
      单价 = max(平均等一只, 打死一只) ÷ 每次击杀的掉落数。
    - **试炼刷怪笼**（`trial_spawner`）：有限批次——每只一轮只刷
      `total_mobs` 只，然后等 30 分钟冷却才能再来一轮。
    - **结构自带**（`entities`，末地城每处 21 只潜影贝）：一趟打完就没了。
      按「跑一趟打完全部」计价：单价 = 一趟成本 ÷ 一趟产出。
      行程进 `cost`，所以引擎拿 N 份就调用 N 次、付 N 次行程。
    """
    per_kill = _effective_per_kill(record, ctx, pack)
    if per_kill <= 0:
        result.uncovered[f"缺每次掉落期望({_short(mob)}):{record.item}"] += 1
        return None
    made = _structure_mob_placed(record, ctx, result, once_caps, mob, per_kill, pack)
    made += _structure_mob_weighted(record, ctx, result, once_caps, mob, per_kill)
    made += _raid_mob(record, ctx, result, once_caps, mob, per_kill)
    if not made:
        # 前面三条都是有数据支撑的（结构内容、刷怪表权重、袭击波次）。
        # 都没有才退到「群系自然刷怪」——那条的等待周期是拍的。
        made += _biome_mob_weighted(record, ctx, result, once_caps, mob, per_kill)
    if not made:
        # 最后退到「条件刷怪」：不在群系刷怪表里、也不属于结构，
        # 要玩家满足某个状态才会出现（幻翼）。
        made += _special_mob(record, result, mob, per_kill)
    if not made:
        result.uncovered[f"缺生物密度({_short(mob)}):{record.item}"] += 1
    return None


# 条件刷怪的生物：不在任何群系刷怪表里（`mob_spawn` 没有它们的行），也不在
# 结构的实体清单里，要靠玩家自己的状态才会出现。
#
# 目前只有幻翼：玩家**连续 3 个游戏日没睡**之后，夜里开始在高空刷新。
# 所以成本 = 熬这 3 天 + 打一只，而不是「去某个群系找」。它不能走
# `_biome_mob_weighted`，因为那条要的是「群系 + 权重」。
SPECIAL_SPAWNS: dict[str, tuple[float, str]] = {
    "minecraft:phantom": (
        gamedata.PHANTOM_DAYS_WITHOUT_SLEEP * gamedata.SECONDS_PER_GAME_DAY,
        "连续 {days} 个游戏日不睡，第 {days} 天夜里在高空开始刷幻翼",
    ),
}


def _special_mob(
    record: source_index.SourceRecord,
    result: GraphActions,
    mob: str,
    per_kill: float,
) -> int:
    """靠玩家状态触发的刷怪（幻翼）。"""
    entry = SPECIAL_SPAWNS.get(mob)
    if entry is None:
        return 0
    wait, template = entry
    result.emit(
        Action(
            action_id=f"special:{_short(record.item)}:{_short(mob)}",
            item=record.item,
            cost=seconds(gamedata.KILL_SECONDS),
            # 熬夜是一次性的：不睡觉就每晚都刷，打第二只不用再熬三天。
            overhead=((f"wait:{_short(mob)}", seconds(wait)),),
            yields={record.item: per_kill},
            requires=_smelt_requirement(record, result),
            label=(
                template.format(days=gamedata.PHANTOM_DAYS_WITHOUT_SLEEP)
                + f"：等 {wait / 60:.0f} 分钟，再打一只（每次掉 {per_kill:g} 个）"
            ),
            source=f"mob_spawn:{mob}",
        )
    )
    return 1




def _raid_mob(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    mob: str,
    per_kill: float,
) -> int:
    """袭击的怪物：按**波次**累加，打到目标出现为止就收工。

    袭击不是随机刷怪，是**事件**：不祥之瓶 → 村庄触发 → 按波次成批出怪。
    波次有顺序，想要第 7 波的唤魔者就得把前 6 波也打完；但反过来，
    只想要第 5 波那 1 只唤魔者时**不必**陪跑到第 7 波。

    所以这里不为「整场」造一个动作，而是**在目标数量变化的每一波各造一个**：
    成本 = 前几波全部怪物的战斗时间 + 波间等待，产出 = 累计到该波的目标数。
    引擎按需求挑最省的截断点，`bg grade` 的整次口径再按取整约束重新选。
    """
    raids = ctx.raid_spawns(mob)
    if not raids:
        return 0
    # 不祥之瓶自己就是触发袭击的前置，从袭击里拿它会自锁。
    # 它的真实来源是袭击队长（前哨站/巡逻队），走 `kill:` 或刷怪权重那条路。
    if record.item == "minecraft:ominous_bottle":
        return 0
    # 袭击只在村庄触发。先确保行程已建好，否则路费会随建图顺序变成 0。
    village = _ensure_capability(ctx, result, once_caps, "minecraft:villages", route="surface")
    if village is None:
        return 0
    travel = result.bundle.provenance.get("travel:minecraft:villages")
    travel_cost = travel.value if travel is not None else 0.0
    if ctx.item_registered("minecraft:ominous_bottle") is False:
        # Without ominous bottles, Bad Omen comes from killing an outpost captain.
        trigger = _ensure_capability(
            ctx, result, once_caps, "minecraft:pillager_outposts", route=""
        )
        if trigger is None:
            return 0
    else:
        trigger = "minecraft:ominous_bottle"
        result.visit(trigger, 0)
    requires: tuple[Requirement, ...] = (
        *_smelt_requirement(record, result),
        # 不祥之瓶喝掉就没了，每打一场要一瓶；前哨站则是「去过就行」。
        Requirement(
            trigger, 1.0, MODE_ONCE if trigger.startswith("capability:") else MODE_PER_USE
        ),
    )
    kill = seconds(gamedata.KILL_SECONDS)
    gap = seconds(gamedata.RAID_WAVE_SECONDS)
    made = 0
    for holder, target, per_wave_total, per_wave_target in raids:
        stop_at = {wave for wave, _ in per_wave_target}
        cum_monsters = 0.0
        cum_target = 0.0
        for wave, amount in per_wave_total:
            cum_monsters += amount
            cum_target += dict(per_wave_target).get(wave, 0.0)
            if wave not in stop_at:
                continue
            cost = travel_cost + cum_monsters * kill + (wave - 1) * gap
            yields = cum_target * per_kill
            action = Action(
                action_id=f"raid:{_short(record.item)}:{_short(mob)}:{_short(holder)}:w{wave}",
                item=record.item,
                cost=cost,
                yields={record.item: yields},
                requires=requires,
                label=(
                    f"打袭击到第 {wave} 波收工（{_short(holder)}，"
                    f"前 {wave} 波共 {cum_monsters:g} 只，累计 {_short(mob)} {cum_target:g} 只；"
                    f"行程 {travel_cost:.2f} TU + 战斗 {cum_monsters * gamedata.KILL_SECONDS:g}s"
                    f" + 波间 {(wave - 1) * gamedata.RAID_WAVE_SECONDS:g}s），"
                    f"每只掉 {per_kill:g} 个"
                ),
                source=f"mob_spawn:{mob}",
            )
            result.emit(action)
            made += 1
    return made



def _structure_mob_placed(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    mob: str,
    per_kill: float,
    pack: str | None = None,
) -> int:
    """结构里实测到的生物：刷怪笼或已生成的实体。

    `mob_spawner` 是**无限刷**：找到一处后每 200–800 tick（期望 25s）刷一批，
    每批尝试 4 只，所以单价只按等待时间摊，不受 `per_start` 限制；`trial_spawner`
    相反：每只一轮只刷 `total_mobs` 只（默认 6，`spawner_config.jsonl`），
    然后进入 30 分钟冷却，是有上限的批次。
    """
    placed = ctx.structure_mob_sources(mob)
    if not placed:
        return 0
    waiting = seconds(max(gamedata.SPAWNER_SECONDS_PER_MOB, gamedata.KILL_SECONDS))
    trial_waiting = seconds(max(gamedata.TRIAL_SPAWNER_WAIT_SECONDS, gamedata.KILL_SECONDS))
    kinds_by_place: dict[tuple[str, str], set[str]] = {}
    for structure, _per_start, _variant, kind in placed:
        kinds_by_place.setdefault((structure, mob), set()).add(kind)
    pack_version = pack or ctx.pack_version()
    made = 0
    for structure, per_start, variant, kind in placed:
        # 刷怪笼要先找到有它的那种变体；`entities` / `spawned` 是「跑一趟打完」，
        # `per_start` 已经按变体平均过，路费按集合算。
        hosts = (
            ctx.structure_mob_variants(mob, structure, kind) if kind.endswith("spawner") else None
        )
        if hosts and kind == "trial_spawner":
            # `hosts` 表示到了有它的那一处；试炼刷怪笼每轮按条件数量计。
            # `mob_spawner` 的成本只用等待周期，`per_start` 仅用于标签，保留真实均值。
            per_start = max(1.0, per_start)
        cap = _ensure_capability(ctx, result, once_caps, structure, route="", variants=hosts)
        if cap is None:
            continue
        requires: tuple[Requirement, ...] = (
            *_smelt_requirement(record, result),
            Requirement(cap, 1.0, MODE_ONCE),
        )
        travel = result.bundle.provenance.get(f"travel:{structure}")
        travel_cost = travel.value if travel is not None else 0.0
        base_id = (
            f"{'haunt' if kind in ('entities', 'spawned') else 'spawner'}:"
            f"{_short(record.item)}:{_short(mob)}:{_short(structure)}"
        )
        if len(kinds_by_place.get((structure, mob), ())) > 1:
            base_id = f"{base_id}:{kind}"
        if kind in ("entities", "spawned"):
            # 一趟打完：成本是「跑过去 + 把这一处的都打死」，产出是全部掉落。
            # `spawned` 是采集侧从结构定义推出的固定生成量（每座神殿 3 只
            # 远古守卫者），与实测 `entities` 同样的计价口径——都不是无限刷。
            #
            # 行程已在 `cost` 里、每趟都付，所以前置只挂「开门」，不挂结构行程：
            # 再挂一次等于第一趟付两遍。与 `_structure_batches` 同一口径。
            requires = _smelt_requirement(record, result)
            dimension = ctx.structure_dimension(structure)
            access = access_capability(dimension, structure)
            if access is not None:
                resolved = _ensure_access(ctx, result, once_caps, dimension, access)
                requires = (*requires, Requirement(resolved or access, 1.0, MODE_ONCE))
            #
            # `per_start` 小于 1（有的变体没有它）时按期望计，不能抬成 1 只：
            # 那等于宣称每一处都有。
            rounds = per_start
            cost = travel_cost + seconds(gamedata.KILL_SECONDS) * rounds
            yields = rounds * per_kill
            label = (
                f"跑一趟 {_short(structure)}，把里面 {rounds:.1f} 只 {_short(mob)} 都打死"
                f"（每只 {per_kill:g} 个；行程 {travel_cost:.2f} TU + 打 {rounds * gamedata.KILL_SECONDS:g}s）"
            )
            action = Action(
                action_id=base_id,
                item=record.item,
                cost=cost,
                yields={record.item: yields},
                requires=requires,
                label=label,
                source=(
                    "structure_content:entities_per_start"
                    if kind == "entities"
                    else "structure_content:spawned_per_start"
                ),
            )
            result.emit(action)
            made += 1
            continue
        if kind == "trial_spawner":
            total_mobs = structure_spawners.trial_spawner_total_mobs(
                mob, pack_version
            )
            cycle_mobs = max(0.0, per_start) * total_mobs
            cycle_items = cycle_mobs * per_kill
            if cycle_items <= 0:
                continue
            # 第一轮不需要等冷却：每处 per_start 个笼、每笼 total_mobs 只，打完为止。
            first_cost = trial_waiting / per_kill
            first_label = (
                f"在 {_short(variant)} 的试炼刷怪笼刷（{per_start:.2f} 个/处，"
                f"每笼 {total_mobs:g} 只）：一轮共 {cycle_mobs:.2f} 只 "
                f"{_short(mob)}，每只掉 {per_kill:g} 个（首轮不付冷却；"
                f"之后等 {gamedata.TRIAL_SPAWNER_COOLDOWN_SECONDS / 60:g} 分钟）"
            )
            result.emit(
                Action(
                    action_id=base_id,
                    item=record.item,
                    cost=first_cost,
                    yields={record.item: 1.0},
                    capacity=cycle_items,
                    requires=requires,
                    label=first_label,
                    source="structure_content:spawners_per_start",
                )
            )
            made += 1
            # 冷却结束后可以再来一轮；一轮的固定冷却摊到该轮产量上。
            cooldown = seconds(gamedata.TRIAL_SPAWNER_COOLDOWN_SECONDS)
            repeat_cost = (cooldown + cycle_mobs * trial_waiting) / cycle_items
            repeat_label = (
                f"等试炼刷怪笼冷却 {gamedata.TRIAL_SPAWNER_COOLDOWN_SECONDS / 60:g} 分钟后重刷 "
                f"{_short(variant)}：一轮 {cycle_mobs:.2f} 只 {_short(mob)}，"
                f"每只掉 {per_kill:g} 个"
            )
            result.emit(
                Action(
                    action_id=f"{base_id}:cooldown",
                    item=record.item,
                    cost=repeat_cost,
                    yields={record.item: 1.0},
                    requires=requires,
                    label=repeat_label,
                    source="structure_content:spawners_per_start",
                )
            )
            made += 1
            continue
        # `mob_spawner`：找到一处后无限刷，只按等一只的周期计；击杀并行在等待
        # 窗口里，`per_start` 只描述每处几个笼，不影响无限刷的单价。
        cost = waiting / per_kill
        label = (
            f"在 {_short(variant)} 的刷怪笼边刷（mob_spawner，每处 {per_start:.2f} 个）："
            f"每 {gamedata.SPAWNER_WAIT_SECONDS:g}s 刷一批，"
            f"平均 {gamedata.SPAWNER_SECONDS_PER_MOB:.1f}s 一只（击杀并行在里面），"
            f"每次掉 {per_kill:g} 个"
        )
        action = Action(
            action_id=base_id,
            item=record.item,
            cost=cost,
            yields={record.item: 1.0},
            requires=requires,
            label=label,
            source="structure_content:spawners_per_start",
        )
        result.emit(action)
        made += 1
    return made



def _structure_mob_weighted(
    record: source_index.SourceRecord,
    ctx: CaseContext,
    result: GraphActions,
    once_caps: set[str],
    mob: str,
    per_kill: float,
) -> int:
    """结构刷怪表的权重：结构内部无限刷，但要先刷到目标生物。

    RA 的刷怪表只给相对权重，不给刷怪速率。权重占比 `w / W`（同 `category` 内）
    就是「刷出来的是它」的机率，所以要拿一只平均得打死 `W / w` 只。
    每只按「等一只 + 打一只」计。

    **区域自然刷怪**（要塞的凋灵骷髅、海底神殿的守卫者）没有 200–800 tick 的
    确定性延迟，受 mobcap 与光照影响，所以周期用 `NATURAL_SPAWN_SECONDS`，
    与 `_biome_mob_weighted` 同一口径。写在结构模板里的（堡垒宝藏室的岩浆怪、
    府邸的蜘蛛）其实是刷怪笼，周期用 `SPAWNER_SECONDS_PER_MOB`。

    这是 `monument` → 守卫者、`fortress` → 凋灵骷髅这类来源唯一的入口：
    它们的容器内容全空（H3），只能靠刷怪权重算。
    """
    made = 0
    seen: set[str] = set()
    for route in ctx.structure_spawn_routes(mob):
        set_id, weight, total, category = (
            route.structure_set, route.weight, route.total, route.category
        )
        cap = _ensure_capability(
            ctx, result, once_caps, set_id, route="", variants=route.hosts
        )
        if cap is None:
            continue
        requires: tuple[Requirement, ...] = (
            *_smelt_requirement(record, result),
            Requirement(cap, 1.0, MODE_ONCE),
        )
        base_id = f"haunt:{_short(record.item)}:{_short(mob)}:{_short(set_id)}:pool"
        action_id = base_id
        if action_id in seen:
            # 同一集合的另一条来源（机率更低、但路更近）。后缀先带所在变体与
            # 刷怪类型，仍撞车时再加序号，保证不会让后一条被去重吞掉。
            kind = "spawner" if route.is_spawner else "natural"
            suffix = "+".join(_short(name) for name in sorted(route.hosts))
            label = f"{suffix}:{kind}" if suffix else kind
            action_id = f"{base_id}:{label}"
            number = 2
            while action_id in seen:
                action_id = f"{base_id}:{label}:{number}"
                number += 1
        seen.add(action_id)
        per_mob = (
            gamedata.SPAWNER_SECONDS_PER_MOB if route.is_spawner else gamedata.NATURAL_SPAWN_SECONDS
        )
        cycle = seconds(max(per_mob, gamedata.KILL_SECONDS))
        share = weight / total
        kills = max(1.0, round(1.0 / share, 2))
        # 行程由上面的 `once` 前置承担：到了就在里面一直等，不随件数重付。
        cost = kills * cycle
        # 同 `_biome_mob_weighted`：打死 `kills` 只里只有一只是目标生物。
        yields = per_kill
        action = Action(
            action_id=action_id,
            item=record.item,
            cost=cost,
            yields={record.item: yields},
            requires=requires,
            label=(
                f"在 {_short(set_id)} 里等刷怪（{_short(mob)} 占 {category or '同类'}"
                f" 权重的 {share * 100:.0f}%，平均打死 {kills:.2f} 只才出 1 只；"
                f"{kills * max(per_mob, gamedata.KILL_SECONDS):g}s"
                f"（等待与击杀取大者）），"
                f"这只掉 {per_kill:g} 个"
            ),
            source=f"mob_spawn:{mob}",
        )
        result.emit(action)
        made += 1
    return made
