"""结构集合登记：从上游产物派生，不手抄。

三张映射表都可以从上游算出来，只有「上游没给的那一点」才留在 TOML：

- **集合 → 变体**：WorldGenStatsCollector 的 `structure-sets.json`
  （`sets[].structures`，权威，含 spacing/separation/salt）。
- **箱子表 → 集合**：上游 `template.jsonl` 的「模板 → loot_tables」
  经「模板 → 集合」聚合。比 `structure_content.loot_tables` 全：后者只数容器
  方块，采集侧不解析 `spawners/`、`equipment/` 这类表。
- **模板目录 → 集合**：两个来源合起来——
  1. `worldgen.jsonl`：structure → start_pool → 递归 template_pool →
     模板 location 首段（jigsaw 结构，自动）；
  2. 变体名匹配：首段与变体名相同或是其前缀（`mansion/` → `mansion`、
     `ocean_ruin/` → `ocean_ruin_*`），再看这些变体所属集合是否唯一。

剩下必须手写的只有两类（`data/knowledge/structure_sets.toml`）：

- `[template_prefix_aliases]`：命名对不上又派生不出的首段，
  如 `underwater_ruin/` → `minecraft:ocean_ruins`。
- `[feature_members]`：没有 `worldgen/structure_set` 定义的集合
  （沙漠水井、地牢），它们不在 `structure-sets.json` 里。

派生结果落 `data/stats/<pack>/structure_sets.json`，由 `bg data ingest` 写，
`StructureMaps` 读它优先于 TOML。
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REGISTRY_NAME = "structure_sets.json"
REGISTRY_VERSION = 1


class RegistryError(ValueError):
    """派生所需的产物缺失或自相矛盾。"""


@dataclass
class StructureRegistry:
    """派生出来的三张表 + 间距，以及派生过程中无法自动裁决的项。"""

    pack_version: str = ""
    run: str = ""
    members: dict[str, tuple[str, ...]] = field(default_factory=dict)
    loot_prefixes: dict[str, str] = field(default_factory=dict)
    template_prefixes: dict[str, str] = field(default_factory=dict)
    spacing: dict[str, float] = field(default_factory=dict)
    # 同一张表被多个集合引用，无法自动裁决 → 需要 TOML 的 `[loot_aliases]`。
    ambiguous_tables: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # 一个模板首段都派生不出 → 需要 TOML 的 `[template_prefix_aliases]`。
    unresolved_template_segments: tuple[str, ...] = ()
    # 变体名匹配与 jigsaw 追溯给出不同集合 → 命名规则变了，要人工确认。
    prefix_conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # 派生信息来源（写进文件便于事后核对）。
    derived_from: tuple[str, ...] = ()

    # -------------------------------------------------------------- 查询
    def set_of(self, variant: str) -> str | None:
        for set_id, variants in self.members.items():
            if variant in variants:
                return set_id
        return None

    def as_dict(self) -> dict:
        return {
            "layout_version": REGISTRY_VERSION,
            "pack_version": self.pack_version,
            "run": self.run,
            "derived_from": list(self.derived_from),
            "members": {key: list(value) for key, value in sorted(self.members.items())},
            "loot_prefixes": dict(sorted(self.loot_prefixes.items())),
            "template_prefixes": dict(sorted(self.template_prefixes.items())),
            "spacing": dict(sorted(self.spacing.items())),
            "ambiguous_tables": {
                key: list(value) for key, value in sorted(self.ambiguous_tables.items())
            },
            "unresolved_template_segments": list(self.unresolved_template_segments),
            "prefix_conflicts": {
                key: list(value) for key, value in sorted(self.prefix_conflicts.items())
            },
        }


# ------------------------------------------------------------------ 读产物


def _read_jsonl(path: Path):
    if not path.exists():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


def _rel_id(raw_id: str, kind: str) -> str:
    """`data/minecraft/worldgen/<kind>/a/b` → `a/b`（去掉命名空间与目录前缀）。"""
    marker = f"worldgen/{kind}/"
    rest = raw_id.split(marker, 1)[1] if marker in raw_id else raw_id
    return rest.removeprefix("minecraft:")


def _worldgen_maps(path: Path) -> tuple[dict[str, str], dict[str, list[str]], dict[str, list[str]]]:
    """返回 (变体 → start_pool, pool → 模板路径, pool → 子 pool)。"""
    structures: dict[str, str] = {}
    templates: dict[str, list[str]] = {}
    children: dict[str, list[str]] = {}
    for rec in _read_jsonl(path) or ():
        payload = rec.get("payload") or {}
        kind = payload.get("worldgen_kind")
        raw = payload.get("id") or ""
        if kind == "structure":
            pool = payload.get("start_pool")
            if isinstance(pool, str):
                structures[_rel_id(raw, "structure")] = pool.removeprefix("minecraft:")
        elif kind == "template_pool":
            pool_id = _rel_id(raw, "template_pool")
            locations: list[str] = []
            sub_pools: list[str] = []
            for element in payload.get("elements") or []:
                location = element.get("location")
                if isinstance(location, str):
                    locations.append(location.removeprefix("minecraft:"))
                sub = element.get("pool")
                if isinstance(sub, str):
                    sub_pools.append(sub.removeprefix("minecraft:"))
            templates[pool_id] = locations
            if sub_pools:
                children[pool_id] = sub_pools
    return structures, templates, children


def _template_rows(path: Path) -> dict[str, tuple[str, ...]]:
    """模板路径 → 它挂的 loot table id（去命名空间）。

    **包含没有箱子的模板**（值为空元组）：模板首段还要回答「这个方块由哪个
    结构放置」，那件事与有没有箱子无关。
    """
    out: dict[str, tuple[str, ...]] = {}
    for rec in _read_jsonl(path) or ():
        payload = rec.get("payload") or {}
        template = payload.get("template")
        if not isinstance(template, str):
            continue
        tables: list[str] = []
        for cell in payload.get("loot_tables") or []:
            table = cell.get("table") if isinstance(cell, dict) else None
            if isinstance(table, str):
                tables.append(table.partition(":")[2] or table)
        out[template] = tuple(sorted(set(tables)))
    return out


# ------------------------------------------------------------------ 派生


def _walk_pools(pool: str, templates, children, seen: set[str]) -> set[str]:
    if pool in seen:
        return set()
    seen.add(pool)
    found = set(templates.get(pool, ()))
    for child in children.get(pool, ()):
        found |= _walk_pools(child, templates, children, seen)
    return found


def _segments(paths) -> set[str]:
    return {path.split("/", 1)[0] + "/" for path in paths if "/" in path}


def _graph_segments(paths) -> set[str]:
    """`data/minecraft/structure/village/x` 这类完整路径 → 相对首段。

    与 `StructureMaps.set_for_template` 的归一规则保持一致：
    先去掉开头的 `data/`，再去掉命名空间目录与 `structure(s)/`。
    """
    out: set[str] = set()
    for path in paths:
        normalized = path.replace("data/", "", 1)
        rest = re.sub(r"^[^/]+/structures?/", "", normalized, count=1)
        if "/" in rest:
            out.add(rest.split("/", 1)[0] + "/")
    return out


def _variant_segment_match(segment: str, variants) -> str | None:
    """首段与变体名的粗匹配：相同，或一方是另一方的前缀。

    变体带命名空间（`minecraft:village_plains`），首段不带，比较前先去掉。
    返回唯一所属的集合；候选横跨多个集合或没有候选时返回 `None`。
    """
    bare = segment.rstrip("/")
    owners = {
        set_id
        for variant, set_id in variants.items()
        if (short := variant.partition(":")[2] or variant)
        and (short == bare or short.startswith(bare) or bare.startswith(short))
    }
    return owners.pop() if len(owners) == 1 else None


def derive(
    *,
    pack_version: str,
    run_dir: Path,
    worldgen_facts: Path,
    template_facts: Path,
    aliases: dict[str, str] | None = None,
    feature_members: dict[str, tuple[str, ...]] | None = None,
    loot_aliases: dict[str, str] | None = None,
    content_tables: dict[str, tuple[str, ...]] | None = None,
    exclude_variants: tuple[str, ...] = (),
    graph_template_paths: tuple[str, ...] = (),
    ignored_segments: tuple[str, ...] = (),
) -> StructureRegistry:
    """从一次统计运行目录 + 上游事实派生三张表。

    `content_tables`：变体 → 该变体里实际出现的箱子表（来自
    `structure_content`，即世界扫描结果）。它与 `template_facts` 互补——
    前者按**变体**记录、覆盖广（end_city / mansion / shipwreck 的箱子只在
    这里出现），后者按**模板**记录、覆盖窄（但能认出 `abandoned_camp` 这类
    扫描不到容器的结构）。两边取并集。

    `aliases` / `feature_members` / `loot_aliases` 是 TOML 里人工登记的部分
    （上游没给的信息），派生时作为补充与兜底。
    """
    run_dir = Path(run_dir)
    sets_path = run_dir / "structure-sets.json"
    if not sets_path.exists():
        raise RegistryError(
            f"{run_dir} 缺 structure-sets.json（采集侧需要 2026-11-29 之后的版本）"
        )
    doc = json.loads(sets_path.read_text(encoding="utf-8"))

    members: dict[str, tuple[str, ...]] = {}
    spacing: dict[str, float] = {}
    for entry in doc.get("sets") or ():
        set_id = entry.get("id")
        if not isinstance(set_id, str):
            continue
        structures = tuple(sorted(v for v in entry.get("structures") or () if isinstance(v, str)))
        if structures:
            members[set_id] = structures
        amount = entry.get("spacing")
        if isinstance(amount, (int, float)):
            spacing[set_id] = float(amount)
    for set_id, variants in (feature_members or {}).items():
        members.setdefault(set_id, tuple(variants))

    variant_owner = {variant: set_id for set_id, variants in members.items() for variant in variants}

    structures, pool_templates, pool_children = _worldgen_maps(Path(worldgen_facts))
    template_rows = _template_rows(Path(template_facts))
    # 首段域 = 模板文件 ∪ graph 里的模板引用。两边都有对方没有的：
    # `template.jsonl` 含 `nether_fossils/`，graph 含 `spring/`（feature 模板）。
    all_segments = _segments(template_rows) | _graph_segments(graph_template_paths)
    template_loot = {t: tables for t, tables in template_rows.items() if tables}

    # 地牢（`monster_room`）是「通用房间」，世界扫描会把村庄/神庙里的箱子也
    # 算到它头上（实测 `chests/village/village_plains_house` 同时归属
    # monster_rooms 与 villages）。它又没有 `worldgen/structure_set`，本来是
    # feature。拿它当 loot 归属候选只会制造歧义，所以由 `exclude_variants`
    # 排除，地牢的箱子表留在 TOML 的 `[loot_aliases]`。
    excluded = set(exclude_variants)

    # ---- 模板首段 → 集合
    # 1. 变体名匹配：覆盖非 jigsaw 结构（它们没有 start_pool 可追）。
    template_prefixes: dict[str, str] = {}
    for segment in sorted(all_segments):
        set_id = _variant_segment_match(segment, variant_owner)
        if set_id is not None:
            template_prefixes[segment] = set_id

    # 2. jigsaw 追溯：start_pool → 递归 template_pool → 模板首段。
    #    对已匹配的首段只做一致性校验（两边不符说明命名规则变了，记进冲突）。
    conflicts: dict[str, tuple[str, ...]] = {}
    for variant, pool in structures.items():
        owner = variant_owner.get(variant)
        if owner is None:
            continue
        for template in _walk_pools(pool, pool_templates, pool_children, set()):
            if "/" not in template:
                continue
            segment = template.split("/", 1)[0] + "/"
            known = template_prefixes.get(segment)
            if known is None:
                template_prefixes[segment] = owner
            elif known != owner:
                conflicts[segment] = tuple(sorted({known, owner}))

    # 3. 人工别名兜底（上游命名与变体名对不上的首段）。
    for segment, set_id in (aliases or {}).items():
        template_prefixes[segment] = set_id

    unresolved = tuple(
        sorted(
            segment
            for segment in all_segments
            if segment not in template_prefixes and segment not in ignored_segments
        )
    )

    # ---- loot table → 集合（两个来源取并集）
    owners: dict[str, set[str]] = {}
    for template, tables in template_loot.items():
        segment = template.split("/", 1)[0] + "/"
        set_id = template_prefixes.get(segment)
        if set_id is None:
            continue
        for table in tables:
            owners.setdefault(table, set()).add(set_id)
    for variant, tables in (content_tables or {}).items():
        if variant in excluded:
            continue
        set_id = variant_owner.get(variant) or variant_owner.get(f"minecraft:{variant}")
        if set_id is None:
            continue
        for table in tables:
            owners.setdefault(table.partition(":")[2] or table, set()).add(set_id)

    loot_prefixes: dict[str, str] = {}
    ambiguous: dict[str, tuple[str, ...]] = {}
    for table, candidates in sorted(owners.items()):
        manual = (loot_aliases or {}).get(table)
        if manual is not None:
            loot_prefixes[table] = manual
        elif len(candidates) == 1:
            loot_prefixes[table] = next(iter(candidates))
        else:
            ambiguous[table] = tuple(sorted(candidates))
    # 人工登记的「上游没记录归属」的表（如 `chests/ocean_monument`：
    # 采集侧没在纪念碑里扫到容器方块）。
    for table, set_id in (loot_aliases or {}).items():
        loot_prefixes.setdefault(table, set_id)

    return StructureRegistry(
        pack_version=pack_version,
        run=run_dir.name,
        members=members,
        loot_prefixes=loot_prefixes,
        template_prefixes=template_prefixes,
        spacing=spacing,
        ambiguous_tables=ambiguous,
        unresolved_template_segments=unresolved,
        prefix_conflicts=conflicts,
        derived_from=(
            f"{run_dir.name}/structure-sets.json",
            "recipe-analysis/facts/worldgen.jsonl",
            "recipe-analysis/facts/template.jsonl",
            "stats/structure_content",
        ),
    )


# ------------------------------------------------------------------ 读写


def dump(registry: StructureRegistry, stats_dir: Path) -> Path:
    """写到 `<stats_dir>/structure_sets.json`，键排序保证两次写出逐字节一致。"""
    stats_dir = Path(stats_dir)
    stats_dir.mkdir(parents=True, exist_ok=True)
    path = stats_dir / REGISTRY_NAME
    path.write_text(
        json.dumps(registry.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def load(stats_dir: Path) -> StructureRegistry | None:
    """读派生文件；不存在返回 `None`（旧快照）。"""
    path = Path(stats_dir) / REGISTRY_NAME
    if not path.exists():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("layout_version") != REGISTRY_VERSION:
        raise RegistryError(
            f"{path} 的 layout_version={doc.get('layout_version')!r}，只认 {REGISTRY_VERSION}"
        )
    return StructureRegistry(
        pack_version=doc.get("pack_version", ""),
        run=doc.get("run", ""),
        members={k: tuple(v) for k, v in (doc.get("members") or {}).items()},
        loot_prefixes=dict(doc.get("loot_prefixes") or {}),
        template_prefixes=dict(doc.get("template_prefixes") or {}),
        spacing=dict(doc.get("spacing") or {}),
        ambiguous_tables={k: tuple(v) for k, v in (doc.get("ambiguous_tables") or {}).items()},
        unresolved_template_segments=tuple(doc.get("unresolved_template_segments") or ()),
        prefix_conflicts={k: tuple(v) for k, v in (doc.get("prefix_conflicts") or {}).items()},
        derived_from=tuple(doc.get("derived_from") or ()),
    )


def read_knowledge(path: Path) -> tuple[dict[str, str], dict[str, tuple[str, ...]], dict[str, str]]:
    """读 TOML 里人工登记的三项：(模板别名, feature 成员, loot 别名)。"""
    path = Path(path)
    if not path.exists():
        return {}, {}, {}
    with path.open("rb") as handle:
        doc = tomllib.load(handle)
    aliases = {str(k): str(v) for k, v in (doc.get("template_prefix_aliases") or {}).items()}
    feature = {
        str(k): tuple(str(item) for item in v)
        for k, v in (doc.get("feature_members") or {}).items()
    }
    loot = {str(k): str(v) for k, v in (doc.get("loot_aliases") or {}).items()}
    return aliases, feature, loot
