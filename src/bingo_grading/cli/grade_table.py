"""难度表：联合构建、逐件取价、直方图。`cmd_grade` 的私有实现都在这里。"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from ..case.context import CaseContext, CaseError
from ..plan import PlanError, SolveError, Solved, SupplyError, TierError
from ..plan import solve as solve_plan
from .. import grade as grade_module
from .. import histogram as histogram_module
from .. import tiering, units
from ..sources import actions as source_actions
from ..sources import actionsets
from ..sources import graph as graph_module
from ..sources import index as source_index
from ..sources.actions.transmute import code_table_products

from .grade_cache import GradeCache, Price
from .common import _close, _progress, _write_console, index_path, print_json, stats_path




def _grade_items(args: argparse.Namespace) -> list[str]:
    """从 `--item`（可重复、可逗号分隔）与 `--file` 收集物品名，保序去重。"""
    names: list[str] = []
    for chunk in args.item:
        names.extend(part.strip() for part in chunk.split(",") if part.strip())
    source = getattr(args, "file", None)
    if source:
        path = Path(source)
        if not path.exists():
            raise CaseError(f"物品清单不存在：{path}")
        for line in path.read_text(encoding="utf-8").splitlines():
            # 一行一个物品；`#` 之后是注释，方便在清单里写备注。
            entry = line.split("#", 1)[0].strip()
            if entry:
                names.append(entry)
    seen: set[str] = set()
    unique: list[str] = []
    for name in names:
        # 索引里的物品名都带命名空间；清单里写 `diamond` 也认。
        full = name if ":" in name else f"minecraft:{name}"
        if full not in seen:
            seen.add(full)
            unique.append(full)
    return unique



def _whole_items(
    index_path: Path, extra: tuple[str, ...] = ()
) -> tuple[dict, list[str], dict[str, int]]:
    """来源索引里的全部物品，以及每件的来源条数。

    `extra` adds items without source records (craft-only items) with a count of 0.
    """
    header, records = source_index.read(index_path)
    counts: dict[str, int] = {}
    for record in records:
        counts[record.item] = counts.get(record.item, 0) + 1
    for item in extra:
        counts.setdefault(item, 0)
    return header, sorted(counts), counts



def _build_whole_graph(
    ctx: CaseContext, args: argparse.Namespace, index_path: Path
):
    """一次构建覆盖索引里的全部物品。"""
    header, items, counts = _whole_items(
        index_path,
        (
            *ctx.recipe_outputs(pack=args.pack_version),
            *(
                name
                for name in code_table_products(args.pack_version)
                if ctx.item_registered(name, pack=args.pack_version)
            ),
        ),
    )
    if not items:
        raise CaseError(f"来源索引里没有任何物品：{index_path}")
    print(
        f"来源索引 {header.get('label')}：{len(items)} 个物品、"
        f"{sum(counts.values())} 条来源",
        file=sys.stderr,
    )
    bar = _progress(len(items), "建图")

    def on_visit(index: int, total: int, name: str) -> None:
        if bar is not None:
            bar.set_postfix_str(name.split(":", 1)[-1][:28], refresh=False)
            bar.update(1)

    built = source_actions.build(
        ctx,
        items[0],
        pack=args.pack_version,
        index_path=index_path,
        extra_targets=items[1:],
        progress=on_visit,
    )
    _close(bar)
    return built, items, counts



def _build_and_write(
    ctx: CaseContext,
    args: argparse.Namespace,
    index_path: Path,
    path: Path,
    digest: str,
) -> tuple[dict, Solved]:
    built, items, counts = _build_whole_graph(ctx, args, index_path)
    actionset = built.actionset()
    bar = _progress(1, "求解全库图")
    # 方案 A：与 `bg plan` 一致使用 Pareto 剪枝。
    solved = solve_plan(actionset, items[0], 1.0, prune_dominated=True)
    _close(bar)
    header = actionsets.write(
        path,
        actionset,
        pack=args.pack_version,
        budget=solved.budget,
        sources=counts,
        uncovered=dict(built.uncovered),
        stats_digest=digest,
        no_action_items=built.no_action_items,
        missing_prereqs=dict(built.missing_prereqs),
    )
    return header, solved


def _load_context(args: argparse.Namespace) -> CaseContext:
    path = stats_path(args.pack_version, args.stats)
    if getattr(args, "stats_index", False):
        from ..stats import indexed

        index = actionsets.default_path(args.pack_version).with_name("stats.bgidx")
        return CaseContext(store=indexed.load(path, index), dimension=args.dimension)
    return CaseContext.load(path, dimension=args.dimension)


def _graph_file(
    args: argparse.Namespace, index_path: Path, *, build_missing: bool = False
) -> tuple[actionsets.GraphFile, Solved | None]:
    """读落盘全图。如果本次建图，连同已求好的曲线一起返回。"""
    path = Path(args.actions) if getattr(args, "actions", None) else (
        actionsets.default_path(args.pack_version)
    )
    digest = actionsets.digest_inputs(
        pack=args.pack_version,
        index_path=index_path,
        stats_path=stats_path(args.pack_version, args.stats),
    )
    if not getattr(args, "rebuild", False):
        try:
            return actionsets.read(path, expect_digest=digest), None
        except actionsets.ActionsFileMissing:
            if not build_missing:
                raise
    _, solved = _build_and_write(_load_context(args), args, index_path, path, digest)
    return actionsets.read(path, expect_digest=digest), solved



def _rows_from_curves(
    graph: actionsets.GraphFile,
    actionset,
    solved,
    items: list[str],
    args: argparse.Namespace,
    *,
    bar=None,
    prices: dict[str, Price] | None = None,
    tier_scale: units.TierScale | None = None,
):
    """在一份已求解的曲线上逐件取整次成本。单件与全库共用这一处。"""
    gaps = grade_module.GapCounts.of(graph.uncovered)
    counts = graph.sources
    if tier_scale is None:
        if solved is not None:
            tier_scale = tiering.scale_from_curves(actionset, solved.curves)
        if tier_scale is None:
            tier_scale = tiering.scale_for_graph(graph.actionset, solved)
    # 整次求解器只缓存已定价的状态。同一张图和曲线只建一次索引与搜索表。
    memo = {}
    by_id = {action.action_id: action for action in actionset.actions}

    def quote(name: str) -> Price:
        whole, action_id, label, spread = grade_module.best_whole_cost(
            actionset,
            solved.curves,
            name,
            args.count,
            actions_by_id=by_id,
            memo=memo,
        )
        curve = solved.curve_of(name)
        try:
            segment = curve.segment_at(args.count)
        except SupplyError:
            segment = None
        try:
            amortised = curve.cost(args.count)
        except SupplyError:
            amortised = math.inf
        return Price(
            amortised if math.isfinite(amortised) else None,
            whole,
            action_id or ("" if segment is None else segment.action_id),
            label or ("" if segment is None else segment.label),
            spread,
            len(curve.segments),
        )

    rows = []
    for name in items:
        price = prices.get(name) if prices is not None else None
        if price is None:
            price = quote(name)
            if prices is not None:
                prices[name] = price
        rows.append(
            grade_module.row_of(
                item=name,
                cost=price.cost,
                whole_cost=price.whole,
                feasible=price.whole is not None,
                route=price.route,
                route_label=price.label,
                sources=counts.get(name, 0),
                uncovered=gaps,
                segments=price.segments,
                demand=args.count,
                variance=price.variance,
                tier_scale=tier_scale,
            )
        )
        if bar is not None:
            bar.set_postfix_str(name.split(":", 1)[-1][:28], refresh=False)
            bar.update(1)
    return rows



def _grade_solved(
    graph: actionsets.GraphFile, items: list[str], args: argparse.Namespace,
    *, solved: Solved | None = None,
) -> list:
    """重建后可直接取价，否则对清单的反向可达并集只求一次。"""
    if solved is not None and args.count > 0:
        subset = graph.actionset
    else:
        subset = actionsets.subgraph(graph.actionset, *items)
        try:
            solved = solve_plan(subset, items[0], args.count, prune_dominated=True)
        except (PlanError, SupplyError, TierError, SolveError):
            # 某条不合法的来源不能让其它目标一并失去结果。
            return [_grade_one(graph, name, args) for name in items]
    rows = _rows_from_curves(graph, subset, solved, items, args)
    # 保留单件诊断（目标不存在、容量不足等）。这些异常项单独验证。
    for i, row in enumerate(rows):
        if row.cost_tu is None and len(items) <= grade_module.JOINT_THRESHOLD:
            rows[i] = _grade_one(graph, items[i], args)
    return rows


def _grade_one(graph: actionsets.GraphFile, item: str, args: argparse.Namespace):
    """在落盘的全图里取一件物品的难度。单件失败不影响整张表。

    只保留目标的反向可达子图。
    """
    subset = graph.subgraph(item)
    if not subset.actions:
        return grade_module.row_of(
            item=item,
            cost=None,
            whole_cost=None,
            feasible=False,
            route="",
            route_label="动作图里没有这件物品（它不在来源索引里）；加 `--rebuild` 重建全图",
            sources=graph.sources.get(item, 0),
            uncovered=graph.uncovered,
            segments=0,
        )
    try:
        solved = solve_plan(subset, item, args.count, prune_dominated=True)
    except (PlanError, SupplyError, TierError, SolveError) as exc:
        return grade_module.row_of(
            item=item,
            cost=None,
            whole_cost=None,
            feasible=False,
            route="",
            route_label=f"求解失败：{exc}",
            sources=graph.sources.get(item, 0),
            uncovered=graph.uncovered,
            segments=0,
        )
    curve = solved.curve_of(item)
    feasible = solved.plan.feasible
    if not feasible:
        return grade_module.row_of(
            item=item,
            cost=None,
            whole_cost=None,
            feasible=False,
            route="",
            route_label="求不出可行路线",
            sources=graph.sources.get(item, 0),
            uncovered=graph.uncovered,
            segments=len(curve.segments),
            demand=args.count,
        )
    return _rows_from_curves(graph, subset, solved, [item], args)[0]



def _grade_together(
    ctx: CaseContext, items: list[str], args: argparse.Namespace
) -> int:
    """把整份清单当成**一个组合**求一次买齐的成本。

    与逐件算完再相加的区别：`loot:buried_treasures` 一趟同时给钻石 0.96、
    金锭 4.48、铁锭 8.95，所以「钻石 + 金锭 + 铁锭」跑两趟就够，
    而不是 11.38 + 5.69 + 0.72。共用前置（村庄、末地门）也只收一次。
    """
    try:
        built = source_actions.build(
            ctx, items[0], extra_targets=items[1:], pack=args.pack_version,
            index_path=Path(args.index) if args.index else None,
        )
    except (CaseError, PlanError, SupplyError, TierError) as exc:
        print_json({"error": f"组合拼不出动作图：{exc}"})
        return 1
    aset = built.actionset()
    demands = {item: args.count for item in items}
    # `curves` 必须是真曲线：`best_bundle` 的前置定价走 `plan/whole.py`，
    # 没有曲线就无从递归（此前这里传 `None`，因为老实现完全不用曲线）。
    bundled = solve_plan(aset, items[0], args.count, prune_dominated=True)
    bundle = grade_module.best_bundle(aset, bundled.curves, demands)
    if bundle.cost is None:
        print_json({"error": "组合算不出可行路线", "demands": demands})
        return 1
    # 对照：逐件各求一次整次成本，加起来
    separate = 0.0
    breakdown: list[dict] = []
    # 逐件比较只需要各自的整次价格，目标变化不影响曲线。
    by_id = {a.action_id: a for a in aset.actions}
    memo = {}
    for item in items:
        cost, action_id, label, _spread = grade_module.best_whole_cost(
            aset, bundled.curves, item, args.count, actions_by_id=by_id, memo=memo
        )
        breakdown.append(
            {
                "item": item,
                # 逐件对照用的是整次口径（与 `bundle` 同口径，两者的差才有意义）。
                "whole_cost_tu": None if cost is None else round(cost, 4),
                "route": action_id,
                "route_label": label,
            }
        )
        separate += cost or 0.0
    saving = separate - bundle.cost
    lines = [
        f"组合 {len(items)} 件：一次买齐 {bundle.cost:.2f} TU"
        f"（分别买 {separate:.2f}，省 {saving:.2f}）",
        "",
        f"{'动作':52}{'次数':>6}  覆盖",
    ]
    for step in bundle.steps:
        covers = ", ".join(item.split(":")[-1] for item in step.covers)
        lines.append(f"{step.action_id:52}{step.calls:>6g}  {covers}")
    payload = {
        "pack": args.pack_version,
        "count": args.count,
        "together": {
            "demands": demands,
            **bundle.as_dict(),
            "separate_tu": round(separate, 4),
            "saving_tu": round(saving, 4),
        },
        "separate": breakdown,
        "table": "\n".join(lines),
    }
    if args.out:
        Path(args.out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True),
            encoding="utf-8",
        )
        payload["out"] = str(args.out)
    if args.table:
        print(payload["table"])
    else:
        print_json(payload)
    return 0



def _emit_histogram(rows, actionset, solved, args: argparse.Namespace) -> dict:
    """代价直方图：终端文本 + 可选 HTML 文件。

    横轴是整次成本的对数箱（`--histogram-per-octave` 控制档位数量），每箱一根柱，
    三个维度自下而上堆叠。下界/末地入口的代价用 `best_whole_cost` 算——
    和表里的「整次成本」同一口径，否则线会落在错误的位置。
    """
    if not rows:
        return {"error": "没有可统计的物品"}
    if solved is None:
        # 小批量清单走的是逐件求解，没有全库曲线；这里补一次（直方图本来就要全局）。
        solved = solve_plan(
            actionset, rows[0].item, args.count, prune_dominated=True
        )
    dimensions = histogram_module.classify(actionset)
    per_octave = int(getattr(args, "histogram_per_octave", 4) or 4)
    bins = histogram_module.build_cost_bins(rows, dimensions, per_octave=per_octave)
    by_id = {action.action_id: action for action in actionset.actions}
    marks = []
    for item, label, color in histogram_module.GATES:
        # 门只开一次，与要几件目标无关（`tiering` 的锚点也按 1 次算）。
        whole, _action_id, _label, _spread = grade_module.best_whole_cost(
            actionset, solved.curves, item, 1.0, actions_by_id=by_id
        )
        if whole is None or not math.isfinite(whole) or whole <= 0:
            continue
        marks.append(histogram_module.Mark(label=label, cost=float(whole), color=color))
    lowest = []
    for dim in (histogram_module.NETHER, histogram_module.END):
        candidates = [
            row
            for row in rows
            if dimensions.get(row.item) == dim and row.whole_cost_tu
        ]
        if candidates:
            cheap = min(candidates, key=lambda row: row.whole_cost_tu)
            lowest.append(
                (
                    histogram_module.DIM_LABEL[dim],
                    cheap.item,
                    float(cheap.whole_cost_tu),
                )
            )
    # 细档虚线标度：以主世界为参考尺（第 N 档上界 = reference），之后 ×2 自然延伸。
    # 默认用冻结基线，不跟随当前入口成本；可用参数显式覆盖。
    raw_reference = getattr(args, "histogram_tier_reference", None)
    raw_count = getattr(args, "histogram_tier_count", None)
    reference = (
        float(raw_reference)
        if raw_reference is not None
        else units.OVERWORLD_TIER_REFERENCE
    )
    overworld_tiers = (
        int(raw_count) if raw_count is not None else units.OVERWORLD_TIER_COUNT
    )
    tier_scale = units.TierScale.from_reference(reference, overworld_tiers)
    if raw_reference is not None or raw_count is not None:
        tier_note = (
            "细档虚线标度（显式指定主世界参考尺）："
            f"主世界 {overworld_tiers} 档、第 {overworld_tiers} 档上界 {reference:.2f} TU，"
            "之后按 ×2 自然延伸（下界 / 末地按成本落进 >N 档）"
        )
    else:
        tier_note = (
            "细档虚线标度取冻结基线："
            f"主世界 {overworld_tiers} 档、第 {overworld_tiers} 档上界 {reference:.2f} TU，"
            "之后按 ×2 自然延伸（下界 / 末地按成本落进 >N 档）"
        )
    max_cost = bins[-1].high if bins else None
    tiers = histogram_module.tier_marks(tier_scale, max_cost)
    meta = histogram_module.Meta(
        pack=args.pack_version,
        items=len(rows),
        scored=sum(item.total for item in bins),
        demand=args.count,
        axis="cost",
        per_octave=per_octave,
        skip_empty=True,
        lowest=tuple(lowest),
        tiers=tiers,
        tier_note=tier_note,
    )
    if getattr(args, "histogram", False):
        _write_console(histogram_module.render_text(bins, marks, meta))
    written = []
    for raw_path in getattr(args, "histogram_out", None) or []:
        target = Path(raw_path)
        if target.parent and not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
        # HTML 自己声明 charset，不写 BOM（BOM 会让浏览器把 DOCTYPE 前多一个字符）。
        target.write_text(
            histogram_module.render_html(bins, marks, meta), encoding="utf-8"
        )
        written.append(str(raw_path))
    return {
        "axis": "cost",
        "per_octave": per_octave,
        "bins": [
            {
                "low": round(item.low, 4),
                "high": round(item.high, 4),
                "total": item.total,
                **item.counts,
            }
            for item in bins
        ],
        "marks": [{"label": mark.label, "cost": round(mark.cost, 4)} for mark in marks],
        "dimensions": histogram_module.totals(bins),
        "tier_scale": {
            "frozen": raw_reference is None and raw_count is None,
            "reference": round(tier_scale.reference, 4),
            "overworld_tiers": tier_scale.overworld_tiers,
            "edges": [
                {"tier": mark.tier, "low": round(mark.low, 4)}
                for mark in tiers
            ],
        },
        "out": written,
    }



def _grade_all(args: argparse.Namespace) -> int:
    """全库联合计算：读落盘动作图 + 一次求解 + 逐件取整次成本。

    全库共用一份曲线和整次价格表。指定 --cache-grades 时复用上次价格；
    动作图变更后重算连续曲线，按前置依赖更新整次价格。

    图落盘在 `build/<pack>/actions.jsonl`：存在且输入指纹一致就复用，
    不存在就构建并写盘，指纹不一致则报错要求重建。
    """
    index_path = Path(args.index) if args.index else source_actions.default_index(
        args.pack_version
    )
    path = Path(args.actions) if getattr(args, "actions", None) else (
        actionsets.default_path(args.pack_version)
    )
    try:
        graph, solved = _graph_file(args, index_path, build_missing=True)
    except actionsets.ActionsFileError as exc:
        print_json({"error": str(exc)})
        return 1

    actionset = graph.actionset
    items = graph.targets
    if not items:
        print_json({"error": f"动作图里没有任何目标物品：{path}"})
        return 1
    print(
        f"动作图 {path}：{len(actionset.actions)} 个动作、budget={graph.budget}",
        file=sys.stderr,
    )
    cache = None
    if getattr(args, "cache_grades", False):
        cache = GradeCache.open(
            path, actionset, items, args.count, rebuild=getattr(args, "rebuild", False)
        )
    if cache is not None and cache.hit:
        curve_count, budget = len(cache.signatures), cache.budget
    else:
        # 建图为写入预算已经求过一次。连续曲线与目标件数无关；
        # 后续行仍按 args.count 选择来源和计算整次费用。
        if solved is None or args.count <= 0:
            bar = _progress(1, "求解全库图")
            solved = solve_plan(actionset, items[0], args.count, prune_dominated=True)
            _close(bar)
        curve_count, budget = len(solved.curves), solved.budget
        if cache is not None:
            cache.refresh(actionset, solved.curves, budget)

    counts = graph.sources
    prices = cache.prices if cache is not None else None
    if prices is not None:
        hits = sum(name in prices for name in items)
        print(f"价格缓存：复用 {hits}/{len(items)} 件", file=sys.stderr)
    bar = _progress(len(items), "取整次成本")
    rows = _rows_from_curves(graph, actionset, solved, items, args, bar=bar, prices=prices)
    _close(bar)
    if cache is not None and not cache.hit:
        cache.save(items)

    payload = {
        "pack": args.pack_version,
        "count": args.count,
        "items": [row.as_dict() for row in rows],
        "summary": grade_module.summarize(rows),
        "table": grade_module.render_table(rows),
        "joint": {
            "items": len(items),
            "records": sum(counts.values()),
            "actions": len(actionset.actions),
            "curves": curve_count,
            "budget": budget,
        },
    }
    if args.out:
        Path(args.out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True),
            encoding="utf-8",
        )
    # 1414 行的 JSON 不往终端刷：默认只打摘要，明细走 `--out` / `--table` / `--table-out`。
    brief = {
        key: payload[key] for key in ("pack", "count", "summary", "joint")
    }
    if args.out:
        brief["out"] = str(args.out)
    elif not args.table and not getattr(args, "table_out", None):
        brief["hint"] = "明细用 --out 落盘，或加 --table 打对齐表格、--table-out 写表格文件"
    if getattr(args, "table_out", None):
        brief["table_out"] = [
            {"path": str(path), "format": grade_module.render_table_file(rows, path)}
            for path in args.table_out
        ]
    if getattr(args, "histogram", False) or getattr(args, "histogram_out", None):
        brief["histogram"] = _emit_histogram(rows, actionset, solved, args)
    if args.table:
        print(payload["table"])
    print_json(brief)
    return 0
