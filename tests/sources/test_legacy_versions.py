"""1.21 之前的数据形状：方块变换写在代码表里，个别物品用旧名。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from bingo_grading import copper_facts, gamedata, paths
from bingo_grading.case.sources import ActionBundle, seconds
from bingo_grading.sources import constructs
from bingo_grading.sources.actions import mobs, transmute
from bingo_grading.sources.actions.graph import GraphActions


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    """一份只有代码表的 `block_transform.jsonl`，没有关系图。"""
    facts = tmp_path / "facts"
    facts.mkdir()
    rows = [
        ("AxeItem.java#STRIPPABLES", "birch_log", "stripped_birch_log"),
        ("WeatheringCopper.java#NEXT_BY_BLOCK", "copper_block", "exposed_copper"),
        ("WeatheringCopper.java#PREVIOUS_BY_BLOCK", "exposed_copper", "copper_block"),
        ("WeatheringCopper.java#PREVIOUS_BY_BLOCK", "weathered_copper", "exposed_copper"),
        ("HoneycombItem.java#WAXABLES", "exposed_copper", "waxed_exposed_copper"),
        ("ShovelItem.java#FLATTENABLES", "dirt", "dirt_path"),
    ]
    (facts / "block_transform.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "payload": {
                        "from": [f"block:minecraft:{source}"],
                        "to": f"block:minecraft:{product}",
                        "transformer": f"net/minecraft/world/{table}",
                        "transformer_kind": "code_table",
                    }
                }
            )
            + "\n"
            for table, source, product in rows
        ),
        encoding="utf-8",
    )
    found = paths.Resolved(tmp_path, paths.LOCAL)
    monkeypatch.setattr(paths, "recipe_analysis", lambda pack: found)
    monkeypatch.setattr(
        paths,
        "block_transform_facts",
        lambda pack, override=None: paths.Resolved(facts / "block_transform.jsonl", paths.LOCAL),
    )
    copper_facts.load.cache_clear()
    yield "old"
    copper_facts.load.cache_clear()


def _graph() -> GraphActions:
    graph = GraphActions(label="t", bundle=ActionBundle(label="t"))
    graph.visit = lambda item, depth: None
    return graph


def test_code_tables_become_transform_routes(legacy: str) -> None:
    ctx = SimpleNamespace(pack_version=lambda: legacy)
    graph = _graph()
    for item in ("stripped_birch_log", "exposed_copper", "waxed_exposed_copper", "dirt_path"):
        transmute._transmute_sources(f"minecraft:{item}", ctx, graph)
    made = {a.action_id: {r.item for r in a.requires} for a in graph.bundle.actions}
    assert made == {
        "transmute:stripped_birch_log:birch_log": {"minecraft:birch_log", "minecraft:wooden_axe"},
        "transmute:exposed_copper:weathered_copper": {
            "minecraft:weathered_copper", "minecraft:wooden_axe",
        },
        "oxidize:exposed_copper": {"minecraft:copper_block"},
        "transmute:waxed_exposed_copper:exposed_copper": {
            "minecraft:exposed_copper", "minecraft:honeycomb",
        },
    }


def test_oxidation_source_is_emitted_once(legacy: str) -> None:
    """方块来源与变换来源都会调用氧化：同一个动作不能 emit 两次记成 gap。"""
    graph = _graph()
    assert transmute._oxidation_source("minecraft:exposed_copper", graph, legacy) == 1
    assert transmute._oxidation_source("minecraft:exposed_copper", graph, legacy) == 1
    actions = [a for a in graph.bundle.actions if a.action_id == "oxidize:exposed_copper"]
    assert len(actions) == 1
    assert not graph.gaps


def test_legacy_products_join_the_grading_targets(legacy: str) -> None:
    assert transmute.code_table_products(legacy) == (
        "minecraft:copper_block",
        "minecraft:exposed_copper",
        "minecraft:stripped_birch_log",
        "minecraft:waxed_exposed_copper",
        "minecraft:weathered_copper",
    )


def test_legacy_scute_is_shed_not_dropped() -> None:
    """旧版鳞甲登记成海龟的掉落，其实是小海龟长大蜕的：要蛋、要等，不是打一只。"""
    graph = _graph()
    record = SimpleNamespace(
        item="minecraft:scute", subject="minecraft:turtle", family="code/death_drops"
    )
    assert mobs._mob(record, SimpleNamespace(), graph, "old", set()) is None
    (action,) = graph.bundle.actions
    assert [r.item for r in action.requires] == ["minecraft:turtle_egg"]
    wait = gamedata.TURTLE_EGG_HATCH_SECONDS + gamedata.TURTLE_GROW_SECONDS
    assert sum(cost for _name, cost in action.overhead) == pytest.approx(seconds(wait))


def test_pumpkin_is_carved_with_shears() -> None:
    (carve,) = constructs.by_product()["minecraft:carved_pumpkin"]
    assert dict(carve.inputs) == {"minecraft:pumpkin": 1.0, "minecraft:shears": 1.0}
    assert carve.once_inputs == ("minecraft:shears",)


def test_legacy_heads_need_a_charged_creeper() -> None:
    graph = _graph()
    record = SimpleNamespace(
        item="minecraft:creeper_head", subject="minecraft:creeper", family="code/death_drops"
    )
    mobs._mob(record, SimpleNamespace(), graph, "old", set())
    (action,) = graph.bundle.actions
    assert [r.item for r in action.requires] == ["capability:charged_creeper"]
