"""结构集合登记覆盖对账。

三张映射表（集合 → 变体 / 箱子表 → 集合 / 模板目录 → 集合）由
`bg data ingest` 从上游产物派生（见 `stats/structure_registry.py`），
本模块只做「派生结果 vs 统计行」的一致性检查：两者同源时应当零差集，
出现差集意味着派生输入缺失或知识表里的别名写错。

两类真实降级仍然存在，只是现在能枚举出来：

- 少了一张表映射（`set_for_table()` 返回 `None`）：该结构的箱子物品
  少一条来源；若它是唯一来源，物品会整个掉进 `no_action_items`。
- 少了集合的变体清单：`containers_per_site()` 取不到变体样本，
  「跑一趟」路线缺席，只能退回逐表路线。

只读统计与派生文件，不改任何数值。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..stats.model import WorldStatStore
from .knowledge import StructureMaps

# 采集侧把**散布特征**也写进 `structure_density`（`source = "feature"`）：
# 沙漠水井、地表岩浆湖。它们没有 `worldgen/structure_set` 定义，
# 也就不需要（也不该）登记到 `[structure_members]`。
FEATURE_SOURCE = "feature"

# 登记在 `[structure_members]`、但统计里没有集合级密度的例外。
# 地牢是 `monster_room` feature，不是 jigsaw 结构，到达成本按体积占比
# （`structure_search_cost`）估，没有 `expected_nearest_distance`。
WITHOUT_DENSITY = frozenset({"minecraft:monster_rooms"})

# 有集合级密度、但**没有变体**的散布特征。地表岩浆湖由
# `stats/importers/worldgen/world.py::_import_lava` 单独写行，没有 `source`
# 字段（不参与 `structure_interior` 的分支），所以按 subject 排除。
WITHOUT_VARIANTS = frozenset({"minecraft:surface_lava_lake"})

# 玩家行为触发的战利品表：由 `NODE_TABLES` / 案例层直接建模，不走「跑一趟
# 结构」。不参与映射对账，否则会被误报成缺口。
BEHAVIOUR_TABLE_PREFIXES = (
    "gameplay/",
    "chests/spawn_bonus_chest",
    "brush/armadillo",
)


def _is_table(subject: str) -> bool:
    """表路径（`chests/village/x`）而不是集合/变体名（`minecraft:villages`）。

    `stats/importers/loot.py` 会为**每个结构集合**再写一行 `loot_expectation`，
    `subject` 是集合名；变体行（`minecraft:desert_well`）来自模板绑定。
    两者的共同点是没有路径分隔符，所以用 `/` 判表——比 `partition(":")[2]`
    可靠：后者在 subject 不带命名空间时（`chests/foo`）会漏判。
    """
    return "/" in subject


def _is_behaviour(table: str) -> bool:
    _, _, rest = table.partition(":")
    return any(rest.startswith(prefix) for prefix in BEHAVIOUR_TABLE_PREFIXES)


@dataclass(frozen=True)
class StructureAudit:
    """五类差集。全部为空才算登记完整。"""

    # 有集合级密度、但没登记变体：跑一趟路线会缺席。
    unregistered_sets: tuple[str, ...] = ()
    # 有结构内容、但没登记在任何集合下：等权平均会少样本。
    unregistered_variants: tuple[str, ...] = ()
    # 箱子/刷扫表映射不到集合：该结构的箱子来源会整条缺席。
    unmapped_tables: tuple[str, ...] = ()
    # 登记了变体、但统计里没有密度行：可能是改名或上游不再测量。
    stale_members: tuple[str, ...] = ()
    # 前缀指向未登记的集合名：拼错或上游改名后没跟着改。
    dangling_prefix_sets: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not any(
            (
                self.unregistered_sets,
                self.unregistered_variants,
                self.unmapped_tables,
                self.stale_members,
                self.dangling_prefix_sets,
            )
        )

    def problems(self) -> list[str]:
        """每条都附「该改哪张表」，升级后照着补即可。"""
        out: list[str] = []
        if self.unregistered_sets:
            out.append(
                f"{len(self.unregistered_sets)} 个结构集合缺变体登记"
                f"（跑一趟路线缺席，重跑 `bg data ingest`）：{_sample(self.unregistered_sets)}"
            )
        if self.unregistered_variants:
            out.append(
                f"{len(self.unregistered_variants)} 个变体不属于任何集合"
                f"（等权平均少样本，重跑 `bg data ingest` 或补 [feature_members]）："
                f"{_sample(self.unregistered_variants)}"
            )
        if self.unmapped_tables:
            out.append(
                f"{len(self.unmapped_tables)} 张箱子表未映射到集合"
                f"（来源整条缺席，重跑 `bg data ingest` 或补 [loot_aliases]）："
                f"{_sample(self.unmapped_tables)}"
            )
        if self.stale_members:
            out.append(
                f"{len(self.stale_members)} 个集合有变体却无密度行"
                f"（重跑 `bg data ingest`；删除后上游不再测量则属正常）："
                f"{_sample(self.stale_members)}"
            )
        if self.dangling_prefix_sets:
            out.append(
                f"{len(self.dangling_prefix_sets)} 个前缀指向未登记的集合"
                f"（映射永远命中不到，改 [template_prefix_aliases] / [loot_aliases]）："
                f"{_sample(self.dangling_prefix_sets)}"
            )
        return out


def _sample(values: tuple[str, ...], limit: int = 5) -> str:
    """列举差集成员。**保留完整 ID**：用户要照着去改 TOML，
    短名（`bastion`）分不清 `minecraft:bastion` 与 `fasbingo:bastion`；
    地形包常常自带命名空间。只限制条数，不裁剪内容。"""
    head = "、".join(values[:limit])
    return head + ("…" if len(values) > limit else "")


def audit(store: WorldStatStore, maps: StructureMaps) -> StructureAudit:
    """统计产物与 TOML 登记表的双向对账。"""
    density_rows = store.of_type("structure_density")
    jigsaw_sets = {
        row.subject for row in density_rows if row.value.get("source") != FEATURE_SOURCE
    }
    feature_sets = {
        row.subject for row in density_rows if row.value.get("source") == FEATURE_SOURCE
    }
    registered = {key for key, _ in maps.members}
    variants = {variant for _, group in maps.members for variant in group}

    content_variants = {row.subject for row in store.of_type("structure_content")}

    tables = {
        row.subject
        for row in store.of_type("loot_expectation")
        if row.value.get("trigger") in ("chest_open", "brush") and _is_table(row.subject)
    }
    unmapped = {
        table
        for table in tables
        if maps.set_for_table(table) is None and not _is_behaviour(table)
    }

    prefix_sets = {
        set_id for _, set_id in (*maps.loot_prefixes, *maps.template_prefixes)
    }

    return StructureAudit(
        unregistered_sets=tuple(
            sorted(jigsaw_sets - registered - WITHOUT_VARIANTS)
        ),
        unregistered_variants=tuple(sorted(content_variants - variants)),
        unmapped_tables=tuple(sorted(unmapped)),
        stale_members=tuple(
            sorted(registered - jigsaw_sets - feature_sets - WITHOUT_DENSITY)
        ),
        dangling_prefix_sets=tuple(sorted(prefix_sets - registered)),
    )
