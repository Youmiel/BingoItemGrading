"""结构间距。"""

from __future__ import annotations


from pathlib import Path
from ...model import WorldStat
from .model import ImportResult, STRUCTURE_FILE, _provenance, _require_dimension, _round


# 结构密度的最低可信样本数。`medium` 下界与上游 `MIN_QUANTILE_SAMPLES` 一致：
# 不足 10 个最近邻样本时采集侧不给分位数，均值也只是几个点的平均。
DENSITY_SAMPLE_THRESHOLDS = ((30, "high"), (10, "medium"))


def _density_confidence(observations: int) -> str:
    """按**观测实例数**给置信度。

    不用扫描区块数：那是维度级的分析分母（几十万），任何集合都会判成 high，
    于是「沙漠水井 2 处」与「村庄 359 处」拿同一个标签，等于没有信息。
    """
    for threshold, level in DENSITY_SAMPLE_THRESHOLDS:
        if observations >= threshold:
            return level
    return "low"


def _import_structures(
    doc: dict, result: ImportResult, pack: str, dimension: str, run_dir: Path
) -> None:
    from ...model import StatError

    payload = _require_dimension(doc, dimension, STRUCTURE_FILE)
    chunks = int(payload.get("chunks") or 0)
    provenance = _provenance(run_dir, STRUCTURE_FILE)

    for group in payload.get("groups") or []:
        set_id = group.get("set")
        set_unknown = False
        if not isinstance(set_id, str):
            # 上游读不到结构集合表时给 `null`（旧版给的是结构 id）。用变体名兜底：
            # 「按变体测」的数据本身是有效的，丢掉反而更糟——成本链路仍能查到
            # （`structure_density` 的 subject 与 `structureIds` 一致），只是
            # 集合级聚合与 `members_of()` 失效。`set_known=False` 让 `bg doctor` 报出来。
            ids = [value for value in (group.get("structureIds") or ()) if isinstance(value, str)]
            if not ids:
                result.gaps["unmapped_provenance"].append(f"结构集合缺失：{group}")
                continue
            set_id = ids[0]
            set_unknown = True

        configured = group.get("configured") or {}
        trimmed = group.get("trimmed") or {}
        measured = trimmed.get("meanNNBlocks") or group.get("meanNNBlocks")

        value: dict = {}
        derived: list[str] = []
        # 置信度按**观测实例数**分级，不按扫描区块数。后者是维度级的分析分母
        # （本份快照 34 万区块），任何集合都会越过 `high` 门槛，于是「沙漠水井
        # 只测到 2 处」和「村庄 359 处」同样是 high——这个标签等于没有信息。
        # 与 `importers/structure.py::_confidence` 的 `starts` 分支取同一套阈值，
        # `medium` 下界 10 对齐上游 `MIN_QUANTILE_SAMPLES`：不足 10 个最近邻
        # 样本时采集侧不输出分位数，均值本身也只是几个点的平均。
        observations = int(group.get("count") or 0)
        confidence = _density_confidence(observations)

        # 采集侧在结构集合表里找不到该集合时，`set` 为 `null`（见上），旧版产物
        # 则把结构 id 塞进 `set` 并给 `setKnown: false`。两种形态都在这里归一：
        # 记 `set_known=False`、降置信度、进 gap，让 `bg doctor` 报出来。
        # 不记的话，集合级查询（`nearest_distance('minecraft:villages')`）会整条
        # 落空 → `_ensure_capability` 返回 None → 行程成本静默归零。
        #
        # `source=feature`（沙漠水井）的 `setKnown` 恒为 false——它不是 jigsaw
        # 结构，本来就不在结构集合表里，这是**设计如此**，不是失配。
        if (set_unknown or group.get("setKnown") is False) and group.get("source") != "feature":
            value["set_known"] = False
            confidence = "low"
            result.gaps.setdefault("unknown_structure_sets", []).append(set_id)

        if measured is not None:
            value["expected_nearest_distance"] = _round(measured)
            derived.append("meanNNBlocks")
            if group.get("medianNNBlocks") is not None:
                value["median_nearest_distance"] = _round(group["medianNNBlocks"])
        elif isinstance(configured.get("spacingChunks"), (int, float)):
            # 测量样本不足（起点太少）时按间距推导。间距是网格边长，
            # 期望最近距离取半个边长，单位从区块换算成方块。
            value["expected_nearest_distance"] = _round(configured["spacingChunks"] * 16 / 2)
            derived.append("configured.spacingChunks")
            confidence = "low"
        else:
            result.gaps["unmapped_provenance"].append(f"{set_id}: 无最近距离测量，也无配置间距")
            continue

        if isinstance(configured.get("spacingChunks"), (int, float)):
            value["spacing"] = configured["spacingChunks"]
        if isinstance(configured.get("separationChunks"), (int, float)):
            value["separation"] = configured["separationChunks"]

        # 分布尾部：下游可在「期望 / 中位数 / 保守估计」之间切换。
        # 采集侧在样本不足时给 null（不写 0），这里按原样跳过。
        quantiles = group.get("quantiles") or {}
        for key, name in (
            ("p25", "p25_nearest_distance"),
            ("p50", "p50_nearest_distance"),
            ("p75", "p75_nearest_distance"),
            ("p90", "p90_nearest_distance"),
        ):
            amount = quantiles.get(key)
            if isinstance(amount, (int, float)):
                value[name] = _round(amount)
        if isinstance(group.get("varianceNN"), (int, float)):
            value["variance_nearest_distance"] = _round(group["varianceNN"])
        if isinstance(group.get("maxNNBlocks"), (int, float)):
            value["max_nearest_distance"] = _round(group["maxNNBlocks"])
        if isinstance(group.get("minNNBlocks"), (int, float)):
            value["min_nearest_distance"] = _round(group["minNNBlocks"])
        if isinstance(group.get("densityPer1000Chunks"), (int, float)):
            value["density_per_1000_chunks"] = _round(group["densityPer1000Chunks"])
        if group.get("source") == "feature":
            value["source"] = "feature"

        value["structure_set"] = set_id
        if group.get("structureIds"):
            value["structure_ids"] = list(group["structureIds"])
        if group.get("count") is not None:
            value["observations"] = int(group["count"])

        # 群系条件是结构生成的必要条件，但收集侧没有测量；留空并写明。
        value["biome_conditions"] = []

        try:
            stat = WorldStat(
                pack_version=pack,
                scope_level="dimension",
                dimension=dimension,
                biome="",
                stat_type="structure_density",
                subject=set_id,
                condition="",
                value=value,
                sample_size=int(group.get("count") or 0),
                confidence=confidence,
                derived_from=tuple(derived),
                provenance=provenance,
                note="观测样本为该范围内结构起点数；样本少时按配置间距推导",
            )
        except StatError as exc:
            result.gaps["unmapped_provenance"].append(f"{set_id}: {exc}")
            continue

        result.rows.append(stat)
        result.imported["structure_density"] = result.imported.get("structure_density", 0) + 1
