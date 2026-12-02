"""结构集合登记对账：五类差集的检出与修复指引。"""

from __future__ import annotations

from pathlib import Path

from bingo_grading.sources.knowledge import load_structure_maps
from bingo_grading.sources.structure_audit import StructureAudit, audit
from bingo_grading.stats import store as stats_store
from bingo_grading.stats.model import WorldStat


def _maps(tmp: Path) -> object:
    (tmp / "structure_sets.toml").write_text(
        """
[loot_prefixes]
"chests/village/" = "minecraft:villages"
"chests/desert_pyramid" = "minecraft:desert_pyramids"

[template_prefixes]
"village/" = "minecraft:villages"

[structure_members]
"minecraft:villages" = ["minecraft:village_plains"]
"minecraft:desert_pyramids" = ["minecraft:desert_pyramid"]
""",
        encoding="utf-8",
    )
    return load_structure_maps(tmp / "structure_sets.toml")


def _stat(stat_type: str, subject: str, value: dict, *, condition: str = "") -> WorldStat:
    return WorldStat(
        pack_version="99.9",
        scope_level="dimension",
        dimension="minecraft:overworld",
        biome="",
        stat_type=stat_type,
        subject=subject,
        condition=condition,
        value=value,
        sample_size=1,
        confidence="high",
        derived_from=(),
        provenance="",
        note="",
    )


def _store(*stats: WorldStat):
    store = stats_store.WorldStatStore()
    for stat in stats:
        store.add(stat)
    return store


def test_clean_when_registration_matches_stats(tmp_path: Path) -> None:
    store = _store(
        _stat("structure_density", "minecraft:villages", {"expected_nearest_distance": 200.0}),
        _stat("structure_density", "minecraft:desert_pyramids", {"expected_nearest_distance": 900.0}),
        _stat("structure_content", "minecraft:village_plains", {"source": "measured"}),
        _stat("structure_content", "minecraft:desert_pyramid", {"source": "measured"}),
        _stat(
            "loot_expectation",
            "minecraft:chests/village/village_plains_house",
            {"trigger": "chest_open", "per_trigger_expected": {"minecraft:bread": 1.0}},
        ),
    )
    report = audit(store, _maps(tmp_path))
    assert report.clean, report.problems()


def test_new_set_from_version_bump_is_reported(tmp_path: Path) -> None:
    """升级后上游多测到一个集合：数据自动进 store，但 TOML 要人工补。"""
    store = _store(
        _stat("structure_density", "minecraft:villages", {"expected_nearest_distance": 200.0}),
        _stat("structure_density", "minecraft:desert_pyramids", {"expected_nearest_distance": 900.0}),
        # 新集合：密度与内容都有，但 members 没登记
        _stat("structure_density", "minecraft:crystal_grotto", {"expected_nearest_distance": 700.0}),
        _stat("structure_content", "minecraft:crystal_grotto_core", {"source": "measured"}),
        # 新表：前缀没登记
        _stat(
            "loot_expectation",
            "minecraft:chests/crystal_grotto",
            {"trigger": "chest_open", "per_trigger_expected": {"minecraft:amethyst_shard": 4.0}},
        ),
        _stat("structure_content", "minecraft:village_plains", {"source": "measured"}),
        _stat("structure_content", "minecraft:desert_pyramid", {"source": "measured"}),
    )
    report = audit(store, _maps(tmp_path))
    assert not report.clean
    assert report.unregistered_sets == ("minecraft:crystal_grotto",)
    assert report.unregistered_variants == ("minecraft:crystal_grotto_core",)
    assert report.unmapped_tables == ("minecraft:chests/crystal_grotto",)
    text = "；".join(report.problems())
    # 三张表现在由 `bg data ingest` 派生，所以指引是「重跑 ingest」
    # 或补最小别名，而不是让人手抄整张表。
    assert "bg data ingest" in text
    assert "[loot_aliases]" in text


def test_feature_rows_do_not_require_variants(tmp_path: Path) -> None:
    """`source=feature`（沙漠水井）不需要登记变体，缺 member 不算缺口。"""
    store = _store(
        _stat("structure_density", "minecraft:villages", {"expected_nearest_distance": 200.0}),
        _stat("structure_density", "minecraft:desert_pyramids", {"expected_nearest_distance": 900.0}),
        _stat(
            "structure_density",
            "minecraft:desert_wells",
            {"expected_nearest_distance": 6700.0, "source": "feature"},
        ),
        _stat("structure_content", "minecraft:village_plains", {"source": "measured"}),
        _stat("structure_content", "minecraft:desert_pyramid", {"source": "measured"}),
    )
    report = audit(store, _maps(tmp_path))
    assert not report.unregistered_sets
    assert report.clean, report.problems()


def test_prefix_pointing_at_unknown_set_is_reported(tmp_path: Path) -> None:
    """前缀值拼错（隧石/堡垒：`minecraft:bastion` vs `nether_complexes`）要能抓到。"""
    path = tmp_path / "structure_sets.toml"
    path.write_text(
        """
[loot_prefixes]
"chests/bastion_" = "minecraft:bastion"

[template_prefixes]
"bastion/" = "minecraft:bastion"

[structure_members]
"minecraft:nether_complexes" = ["minecraft:bastion_remnant"]
""",
        encoding="utf-8",
    )
    store = _store(
        _stat("structure_density", "minecraft:nether_complexes", {"expected_nearest_distance": 150.0}),
        _stat("structure_content", "minecraft:bastion_remnant", {"source": "measured"}),
    )
    report = audit(store, load_structure_maps(path))
    assert report.dangling_prefix_sets == ("minecraft:bastion",)
    assert "minecraft:bastion" in "；".join(report.problems())


def test_removed_set_is_reported_as_stale(tmp_path: Path) -> None:
    """登记的集合在统计里彻底消失（上游删除或改名）：报「过时」而不是「缺」。

    变体级过期**不单独检测**：`abandoned_camp` 有 7 个变体从未被扫到
    （群系稀有，不是过期），无法与真改名区分，只会制造假阳性。
    改名时新名字会出现在 `unregistered_variants` 里，足够提示去查。
    """
    path = tmp_path / "structure_sets.toml"
    path.write_text(
        """
[loot_prefixes]
"chests/village/" = "minecraft:villages"

[structure_members]
"minecraft:villages" = ["minecraft:village_plains"]
"minecraft:removed_set" = ["minecraft:removed_variant"]
""",
        encoding="utf-8",
    )
    store = _store(
        _stat("structure_density", "minecraft:villages", {"expected_nearest_distance": 200.0}),
        _stat("structure_content", "minecraft:village_plains", {"source": "measured"}),
    )
    report = audit(store, load_structure_maps(path))
    assert report.stale_members == ("minecraft:removed_set",)


def test_behaviour_tables_are_not_counted_as_unmapped(tmp_path: Path) -> None:
    """钓鱼/赠礼/以物易物是玩家行为，不走「跑一趟结构」，不该报缺口。"""
    store = _store(
        _stat("structure_density", "minecraft:villages", {"expected_nearest_distance": 200.0}),
        _stat("structure_content", "minecraft:village_plains", {"source": "measured"}),
        _stat(
            "loot_expectation",
            "minecraft:gameplay/fishing/fish",
            {"trigger": "chest_open", "per_trigger_expected": {"minecraft:cod": 1.0}},
        ),
    )
    report = audit(store, load_structure_maps(tmp_path / "structure_sets.toml"))
    assert not report.unmapped_tables


def test_audit_dataclass_reports_each_category() -> None:
    report = StructureAudit(
        unregistered_sets=("minecraft:a",),
        unregistered_variants=("minecraft:b",),
        unmapped_tables=("minecraft:chests/c",),
        stale_members=("minecraft:d",),
        dangling_prefix_sets=("minecraft:e",),
    )
    assert not report.clean
    assert len(report.problems()) == 5
