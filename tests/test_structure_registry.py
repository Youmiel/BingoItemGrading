"""结构集合登记派生：members / loot / template 三张表都从上游算出来。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bingo_grading.stats import structure_registry as reg


def _jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _run(tmp: Path, sets: list[dict]) -> Path:
    run = tmp / "run"
    run.mkdir()
    (run / "structure-sets.json").write_text(
        json.dumps({"schemaVersion": 1, "sets": sets}), encoding="utf-8"
    )
    return run


def _fixture(tmp: Path) -> tuple[Path, Path, Path]:
    """两个集合：jigsaw 的 `village`，以及一个目录名对不上的 `fossil`。"""
    run = _run(
        tmp,
        [
            {
                "id": "minecraft:villages",
                "structures": ["minecraft:village_plains", "minecraft:village_desert"],
                "spacing": 13,
            },
            {"id": "minecraft:nether_fossils", "structures": ["minecraft:nether_fossil"], "spacing": 2},
        ],
    )
    worldgen = _jsonl(
        tmp / "worldgen.jsonl",
        [
            {
                "payload": {
                    "worldgen_kind": "structure",
                    "id": "data/minecraft/worldgen/structure/village_plains",
                    "start_pool": "minecraft:village/plains/town_centers",
                }
            },
            {
                "payload": {
                    "worldgen_kind": "template_pool",
                    "id": "data/minecraft/worldgen/template_pool/village/plains/town_centers",
                    "elements": [{"location": "minecraft:village/plains/town_centers/x"}],
                }
            },
        ],
    )
    templates = _jsonl(
        tmp / "template.jsonl",
        [
            {
                "payload": {
                    "template": "village/plains/houses/x",
                    "loot_tables": [{"table": "minecraft:chests/village/village_plains_house"}],
                }
            },
            {"payload": {"template": "village/plains/houses/empty", "loot_tables": []}},
            {
                "payload": {
                    "template": "fossil/skull_1",
                    "loot_tables": [{"table": "minecraft:chests/fossil"}],
                }
            },
        ],
    )
    return run, worldgen, templates


def test_members_come_from_structure_sets_json(tmp_path: Path) -> None:
    run, worldgen, templates = _fixture(tmp_path)
    registry = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
    )
    assert registry.members["minecraft:villages"] == (
        "minecraft:village_desert",
        "minecraft:village_plains",
    )
    assert registry.spacing["minecraft:villages"] == 13.0


def test_template_prefix_derived_from_jigsaw_pool(tmp_path: Path) -> None:
    run, worldgen, templates = _fixture(tmp_path)
    registry = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
    )
    # `village/` 同时命中变体名前缀与 jigsaw 追溯，两者一致。
    assert registry.template_prefixes["village/"] == "minecraft:villages"
    assert not registry.prefix_conflicts


def test_alias_resolves_segment_whose_name_does_not_match(tmp_path: Path) -> None:
    run, worldgen, templates = _fixture(tmp_path)
    bare = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
    )
    # `fossil/` 既不匹配变体名（`nether_fossil`），也没有 start_pool。
    assert bare.template_prefixes.get("fossil/") is None
    assert bare.unresolved_template_segments == ("fossil/",)

    aliased = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
        aliases={"fossil/": "minecraft:nether_fossils"},
    )
    assert aliased.template_prefixes["fossil/"] == "minecraft:nether_fossils"
    assert aliased.unresolved_template_segments == ()
    # loot 表跟着模板前缀走，所以别名补上后表也自动归位。
    assert aliased.loot_prefixes["chests/fossil"] == "minecraft:nether_fossils"


def test_content_tables_fill_gaps_of_template_facts(tmp_path: Path) -> None:
    """模板事实只覆盖部分结构，世界扫描的 `structure_content` 补另一半。"""
    run, worldgen, templates = _fixture(tmp_path)
    registry = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
        aliases={"fossil/": "minecraft:nether_fossils"},
        content_tables={
            "minecraft:village_desert": ("minecraft:chests/desert_house",),
        },
    )
    assert registry.loot_prefixes["chests/desert_house"] == "minecraft:villages"


def test_ambiguous_table_needs_loot_alias(tmp_path: Path) -> None:
    run, worldgen, templates = _fixture(tmp_path)
    registry = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
        content_tables={
            "minecraft:village_plains": ("minecraft:chests/shared",),
            "minecraft:nether_fossil": ("minecraft:chests/shared",),
        },
    )
    assert registry.ambiguous_tables["chests/shared"] == (
        "minecraft:nether_fossils",
        "minecraft:villages",
    )
    assert "chests/shared" not in registry.loot_prefixes

    resolved = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
        content_tables={
            "minecraft:village_plains": ("minecraft:chests/shared",),
            "minecraft:nether_fossil": ("minecraft:chests/shared",),
        },
        loot_aliases={"chests/shared": "minecraft:villages"},
    )
    assert resolved.loot_prefixes["chests/shared"] == "minecraft:villages"
    assert not resolved.ambiguous_tables


def test_excluded_variants_do_not_claim_tables(tmp_path: Path) -> None:
    """地牢（通用房间）会把别的结构的箱子算到自己头上，派生时要排除。"""
    run, worldgen, templates = _fixture(tmp_path)
    registry = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
        feature_members={"minecraft:monster_rooms": ("minecraft:monster_room",)},
        content_tables={
            "minecraft:monster_room": ("minecraft:chests/village/village_plains_house",),
        },
        exclude_variants=("minecraft:monster_room",),
    )
    assert registry.loot_prefixes["chests/village/village_plains_house"] == "minecraft:villages"
    assert not registry.ambiguous_tables


def test_missing_structure_sets_file_raises(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    with pytest.raises(reg.RegistryError, match="structure-sets.json"):
        reg.derive(
            pack_version="99.9",
            run_dir=run,
            worldgen_facts=tmp_path / "worldgen.jsonl",
            template_facts=tmp_path / "template.jsonl",
        )


def test_dump_and_load_roundtrip(tmp_path: Path) -> None:
    run, worldgen, templates = _fixture(tmp_path)
    registry = reg.derive(
        pack_version="99.9",
        run_dir=run,
        worldgen_facts=worldgen,
        template_facts=templates,
    )
    path = reg.dump(registry, tmp_path / "stats")
    loaded = reg.load(tmp_path / "stats")
    assert loaded is not None
    assert loaded.members == registry.members
    assert loaded.loot_prefixes == registry.loot_prefixes
    assert path.name == reg.REGISTRY_NAME


def test_load_absent_returns_none(tmp_path: Path) -> None:
    assert reg.load(tmp_path / "nowhere") is None
