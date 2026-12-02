"""校验 `datapack_canon.pack.loot` 的产出与 RecipeAnalysis 落盘事实是否一致。

判据：对同一份战利品表 JSON，datapack_canon 归一后的 payload 必须与 RecipeAnalysis 的
`output/<pack>/facts/loot_table.jsonl` 中同表 ID 的 payload 逐字段相同。
覆盖全量原版表与地形包覆盖的表。退出码 0 = 一致。

`map_*` / `product_id` 是适配器在语法层之上补的语义（见 ADR 0026 的分工），
比较时剔除；它们不属于 `datapack_canon.pack.loot` 的职责。

不一致时先确认上游产物是否过期（重跑 `ra ingest --label <pack>`），再查实现。

用法：python tools/check_loot_parity.py [pack]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bingo_grading import paths  # noqa: E402

from datapack_canon.pack.loot import fact_payload, normalize_table, table_id_from_file  # noqa: E402

PACK = sys.argv[1] if len(sys.argv) > 1 else "26.3"


def recorded_payloads() -> dict[str, dict]:
    """读上游事实，索引成 `表 ID → payload`。"""
    source = paths.REF_RECIPE_ANALYSIS / "output" / PACK / "facts" / "loot_table.jsonl"
    out: dict[str, dict] = {}
    if not source.is_file():
        return out
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        payload = row.get("payload")
        if isinstance(payload, dict) and isinstance(payload.get("table"), str):
            out[payload["table"]] = payload
    return out


def canonical_json(value: object) -> str:
    """键序无关的稳定文本，只比较语义。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# 适配器在 payload 上追加的语义字段，不属于语法层。
ANNOTATED_KEYS = frozenset(
    {"product_id", "map_destination", "map_decoration", "map_zoom", "map_structures"}
)


def strip_annotations(value: object) -> object:
    if isinstance(value, dict):
        return {key: strip_annotations(item) for key, item in value.items() if key not in ANNOTATED_KEYS}
    if isinstance(value, list):
        return [strip_annotations(item) for item in value]
    return value


def main() -> int:
    recorded = recorded_payloads()
    if not recorded:
        print(f"没有 {PACK} 的上游事实：{paths.REF_RECIPE_ANALYSIS}/output/{PACK}/facts")
        return 1

    resolved = paths.loot_tables(PACK)
    if not resolved.path.is_dir():
        print(f"没有加载到战利品表目录：{resolved.path}")
        return 1

    base = resolved.path.parents[3]
    checked = 0
    diffs: list[str] = []

    for path in sorted(resolved.path.rglob("*.json")):
        file_label = path.relative_to(base).as_posix()
        table_id = table_id_from_file(file_label)
        want = recorded.get(table_id)
        if want is None:
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            diffs.append(f"{file_label}\n  读取失败：{exc}")
            continue
        if not isinstance(doc, dict):
            continue
        got = fact_payload(normalize_table(doc, table_id))
        checked += 1
        if canonical_json(strip_annotations(want)) != canonical_json(strip_annotations(got)):
            diffs.append(
                f"{file_label}\n  facts : {canonical_json(want)[:400]}\n  new   : {canonical_json(got)[:400]}"
            )

    print(f"checked={checked} diffs={len(diffs)}")
    if diffs:
        out = ROOT / "build" / "loot-parity.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n\n".join(diffs), encoding="utf-8")
        print(out)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
