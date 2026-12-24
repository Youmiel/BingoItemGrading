"""刷怪来源的路费与周期：同一处反复刷时路费只付一次。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bingo_grading import gamedata
from bingo_grading.case.context import Sourced
from bingo_grading.case.context.mobs import SpawnRoute
from bingo_grading.case.sources import ActionBundle, seconds
from bingo_grading.plan import MODE_ONCE, ActionSet, solve
from bingo_grading.plan.whole import whole_choice
from bingo_grading.sources import constructs
from bingo_grading.sources.actions import capabilities, mobs
from bingo_grading.sources.actions.common import _node_table
from bingo_grading.sources.actions.graph import GraphActions
from bingo_grading.sources.index import SourceRecord

ITEM = "minecraft:ender_pearl"
WALK = 40.0
OVERWORLD = "minecraft:overworld"


def _record() -> SourceRecord:
    return SourceRecord(
        item=ITEM,
        source_type="mob_drop",
        subject="minecraft:enderman",
        route="surface",
        prereq=(),
        biomes=(),
        notes=(),
        cycles=(),
        probabilistic=False,
        probability=None,
        is_reverse=False,
        primary_source_hint=None,
        rule_ref="loot:data/minecraft/loot_table/entities/enderman.json#p0e0",
        family="loot",
        truncated=False,
        stat_subject="minecraft:enderman",
    )


def _graph() -> GraphActions:
    graph = GraphActions(label="t", bundle=ActionBundle(label="t"))
    graph.visit = lambda item, depth: None
    return graph


def _ctx(**extra) -> SimpleNamespace:
    travel = Sourced(WALK, "travel", "走过去")
    base = dict(
        biome_spawn_weights=lambda mob: [("minecraft:plains", 1.0, 1.0, "monster")],
        biome_search_cost=lambda biome: (travel, OVERWORLD),
        structure_spawn_routes=lambda mob: [
            SpawnRoute("minecraft:site", {}, 1.0, 1.0, "monster", False)
        ],
        structure_mob_variants=lambda mob, structure, kind: {},
        structure_dimension=lambda structure: OVERWORLD,
        nearest_distance=lambda structure, dimension=None: Sourced(1.0, "structure_density", ""),
        is_underwater_structure=lambda structure: False,
        travel=lambda distance, underground, underwater=False: travel,
        pack_version=lambda: "test",
    )
    return SimpleNamespace(**(base | extra))


def _whole(graph: GraphActions, need: float) -> float:
    aset = ActionSet("t", tuple(graph.bundle.actions))
    solved = solve(aset, ITEM, need)
    return whole_choice(aset, solved.curves, ITEM, need).cost


@pytest.mark.parametrize(
    "emit",
    [
        lambda rec, ctx, graph: mobs._biome_mob_weighted(rec, ctx, graph, set(), rec.subject, 1.0),
        lambda rec, ctx, graph: mobs._structure_mob_weighted(
            rec, ctx, graph, set(), rec.subject, 1.0
        ),
        lambda rec, ctx, graph: mobs._structure_mob_placed(
            rec, ctx, graph, set(), rec.subject, 1.0
        ),
    ],
    ids=["biome", "structure_pool", "spawner"],
)
def test_camping_pays_travel_once(emit) -> None:
    """蹲在一处刷 12 只，只走过去一次：多要 11 件只多付 11 个刷怪周期。"""
    graph = _graph()
    ctx = _ctx(
        structure_mob_sources=lambda mob: [
            ("minecraft:site", 1.0, "minecraft:site", "mob_spawner")
        ]
    )
    assert emit(_record(), ctx, graph) == 1
    action = next(a for a in graph.bundle.actions if a.item == ITEM)
    assert [r.mode for r in action.requires] == [MODE_ONCE]
    assert _whole(graph, 1.0) == pytest.approx(WALK + action.cost)
    assert _whole(graph, 12.0) == pytest.approx(WALK + 12 * action.cost)


def test_biome_bucket_scoop_pays_travel_once() -> None:
    """去群系里舀美西螈同理，路费不随条数重复。"""
    graph = _graph()
    assert mobs._bucket_mob_weighted(_record(), _ctx(), graph, set(), "minecraft:axolotl") == 1
    scoop = next(a for a in graph.bundle.actions if a.action_id.startswith("scoop_spawn:"))
    assert scoop.cost == pytest.approx(
        seconds(gamedata.NATURAL_SPAWN_SECONDS + gamedata.SCOOP_SECONDS)
    )
    assert ("capability:biome:minecraft:plains", MODE_ONCE) in [
        (r.item, r.mode) for r in scoop.requires
    ]


def test_finite_structure_mobs_pay_travel_per_trip() -> None:
    """结构自带的生物打完就没了：跑几趟付几趟路费，第一趟也不能付两遍。"""
    graph = _graph()
    ctx = _ctx(
        structure_mob_sources=lambda mob: [("minecraft:site", 3.0, "minecraft:site", "entities")]
    )
    assert mobs._structure_mob_placed(_record(), ctx, graph, set(), "minecraft:x", 1.0) == 1
    trip = WALK + 3 * seconds(gamedata.KILL_SECONDS)
    assert _whole(graph, 3.0) == pytest.approx(trip)
    assert _whole(graph, 4.0) == pytest.approx(2 * trip)


def test_spawner_is_priced_per_batch() -> None:
    """原版刷怪笼每批尝试 4 只，不是每 25 秒 1 只。"""
    per_mob = gamedata.SPAWNER_SECONDS_PER_MOB
    assert per_mob == pytest.approx(25.0 / (4 * 2 / 3))
    graph = _graph()
    ctx = _ctx(
        structure_mob_sources=lambda mob: [
            ("minecraft:site", 1.0, "minecraft:site", "mob_spawner")
        ]
    )
    mobs._structure_mob_placed(_record(), ctx, graph, set(), "minecraft:x", 0.5)
    action = next(a for a in graph.bundle.actions if a.item == ITEM)
    assert action.cost == pytest.approx(seconds(max(per_mob, gamedata.KILL_SECONDS)) / 0.5)


def test_duplicate_structure_routes_get_unique_action_ids() -> None:
    """同一集合的重复刷怪路由不能因后缀相同而把第二条去重丢掉。"""
    graph = _graph()
    routes = [
        SpawnRoute("minecraft:site", {}, 1.0, 1.0, "monster", False),
        SpawnRoute("minecraft:site", {}, 1.0, 1.0, "monster", False),
    ]
    ctx = _ctx(structure_spawn_routes=lambda mob: routes)
    assert mobs._structure_mob_weighted(_record(), ctx, graph, set(), "minecraft:x", 1.0) == 2
    ids = [a.action_id for a in graph.bundle.actions if a.action_id.startswith("haunt:")]
    assert len(ids) == len(set(ids)) == 2
    assert not graph.gaps


def test_end_portal_counts_prefilled_and_broken_eyes() -> None:
    """框架每格 10% 自带，平均缺 10.8 个；定位扔 3 次、每次 20% 碎，再加 0.6 个。"""
    assert gamedata.END_FRAME_EYES == pytest.approx(10.8)
    portal = next(c for c in constructs.END_CONSTRUCTS if c.id == "end:portal")
    assert dict(portal.inputs)[constructs.ENDER_EYE] == pytest.approx(11.4)


def test_insomnia_wait_is_paid_once() -> None:
    """三天不睡只熬一次：每只掉 0.5 个膜、要 1 个时杀两只，不用熬六天。"""
    graph = _graph()
    assert mobs._special_mob(_record(), graph, "minecraft:phantom", 0.5) == 1
    wait = gamedata.PHANTOM_DAYS_WITHOUT_SLEEP * gamedata.SECONDS_PER_GAME_DAY
    assert _whole(graph, 1.0) == pytest.approx(seconds(wait + 2 * gamedata.KILL_SECONDS))


def test_rare_structure_mob_is_not_rounded_up_to_one() -> None:
    """平均每处 0.25 只，就要跑四处才有一只。"""
    graph = _graph()
    ctx = _ctx(
        structure_mob_sources=lambda mob: [("minecraft:site", 0.25, "minecraft:site", "entities")]
    )
    mobs._structure_mob_placed(_record(), ctx, graph, set(), "minecraft:x", 1.0)
    assert _whole(graph, 1.0) == pytest.approx(4 * WALK + seconds(gamedata.KILL_SECONDS))


@pytest.mark.parametrize("construct", ["end:dragon_breath", "end:bridge", "dragon:kill"])
def test_entering_the_end_is_paid_once(construct: str) -> None:
    """进一次末地就行：接三瓶龙息不该开三次末地门。"""
    entry = next(c for c in constructs.END_CONSTRUCTS if c.id == construct)
    assert entry.mode_for(constructs.THE_END_ACCESS) == MODE_ONCE


def test_outer_island_blocks_need_to_cross_the_void() -> None:
    end = "minecraft:the_end"
    assert capabilities.block_access(end, "minecraft:end_stone") == constructs.THE_END_ACCESS
    assert capabilities.block_access(end, "minecraft:chorus_plant") == constructs.OUTER_END
    assert capabilities.biome_access(end, "minecraft:the_end") == constructs.THE_END_ACCESS
    assert capabilities.biome_access(end, "minecraft:end_highlands") == constructs.OUTER_END
    assert capabilities.block_access(OVERWORLD, "minecraft:stone") is None


def test_casting_obsidian_includes_pouring_time() -> None:
    assert constructs.CASTING.seconds == pytest.approx(
        gamedata.CAST_SECONDS_PER_BLOCK * gamedata.CAST_BATCH
    )


def test_turtle_eggs_hatch_together() -> None:
    """五片鳞甲要五颗蛋，但一起孵、一起长，只等一次。"""
    node = _node_table("minecraft:gameplay/turtle_grow")
    assert node.per_use == (("minecraft:turtle_egg", 1.0),)
    assert node.wait_once == gamedata.TURTLE_EGG_HATCH_SECONDS + gamedata.TURTLE_GROW_SECONDS
    assert node.seconds < 60


@pytest.mark.parametrize("kind", ["mob_spawner", "trial_spawner", "entities"])
def test_unknown_way_to_a_structure_is_not_a_free_trip(kind: str, monkeypatch) -> None:
    """查不到怎么去（没有间距也搜不出来）时放弃路线，不能当成免费到达。"""
    monkeypatch.setattr(capabilities, "_search_cost", lambda ctx, structure: None)
    graph = _graph()
    ctx = _ctx(
        nearest_distance=lambda structure, dimension=None: None,
        structure_mob_sources=lambda mob: [("minecraft:site", 1.0, "minecraft:site", kind)],
    )
    record = _record()
    assert mobs._structure_mob_placed(record, ctx, graph, set(), "minecraft:x", 1.0) == 0
    assert mobs._structure_mob_weighted(record, ctx, graph, set(), "minecraft:x", 1.0) == 0
    assert graph.bundle.actions == []
    assert graph.uncovered["缺结构密度:minecraft:site"] == 2
