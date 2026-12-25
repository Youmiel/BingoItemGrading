"""难度直方图：分档清点、维度判定、两种渲染。"""

from __future__ import annotations

import math
import re

import pytest

from bingo_grading import histogram, units
from bingo_grading.grade import DifficultyRow
from bingo_grading.plan import Action, ActionSet, Requirement


def _row(
    item: str,
    score: int | None,
    whole: float | None = None,
    confidence: str = "high",
) -> DifficultyRow:
    return DifficultyRow(
        item=item,
        score=score,
        tier=None,
        cost_tu=whole,
        whole_cost_tu=whole,
        route="",
        route_label="",
        sources=1,
        uncovered_total=0,
        uncovered_own=0,
        segments=1,
        confidence=confidence,
    )


def _gate_graph() -> ActionSet:
    """最小的三维图：

    - `stone` 徒手可得 → 主世界
    - `nether_ore` 只能在下界拿（它要求先有下界入口）→ 下界后
    - `elytra` 只能在末地拿 → 末地后
    """
    nether = histogram.NETHER_ACCESS
    the_end = histogram.THE_END_ACCESS
    return ActionSet(
        label="toy",
        actions=(
            Action(action_id="mine:stone", item="cobblestone", cost=1.0, yields={"cobblestone": 1.0}),
            Action(
                action_id="portal",
                item=nether,
                cost=1.0,
                yields={nether: 1.0},
            ),
            Action(
                action_id="kill:blaze",
                item="blaze_rod",
                cost=1.0,
                yields={"blaze_rod": 1.0},
                requires=(Requirement(nether, 1.0),),
            ),
            Action(
                action_id="mine:nether_ore",
                item="nether_ore",
                cost=1.0,
                yields={"nether_ore": 1.0},
                requires=(Requirement(nether, 1.0),),
            ),
            Action(
                action_id="end:portal",
                item=the_end,
                cost=1.0,
                yields={the_end: 1.0},
                requires=(Requirement("ender_eye", 1.0),),
            ),
            Action(
                action_id="craft:ender_eye",
                item="ender_eye",
                cost=1.0,
                yields={"ender_eye": 1.0},
                requires=(Requirement("blaze_rod", 1.0),),
            ),
            Action(
                action_id="loot:end_city",
                item="elytra",
                cost=1.0,
                yields={"elytra": 1.0},
                requires=(Requirement(the_end, 1.0),),
            ),
        ),
    )


def test_classify_splits_by_first_reachable_dimension() -> None:
    """维度按「能不能不用那道门拿到」判定，不是按物品通常在哪出现。"""
    dims = histogram.classify(_gate_graph())
    assert dims["cobblestone"] == histogram.EARTH
    assert dims["nether_ore"] == histogram.NETHER
    # 烈焰棒虽然在下界拿，但它和 nether_access 互为前置 → 判成下界后
    assert dims["blaze_rod"] == histogram.NETHER
    assert dims["elytra"] == histogram.END
    assert dims["ender_eye"] == histogram.NETHER


def test_build_bins_fills_gaps_and_skips_unscored() -> None:
    """空档要补零（否则横轴会缺格），没分数的物品不进图。"""
    dims = {"a": histogram.EARTH, "b": histogram.NETHER, "c": histogram.END}
    rows = [
        _row("a", 0),
        _row("b", 2),
        _row("c", 2),
        _row("d", None),
    ]
    bins = histogram.build_bins(rows, dims)
    assert [item.score for item in bins] == [0, 1, 2]
    assert bins[1].total == 0, "空档补零"
    assert bins[2].counts[histogram.NETHER] == 1
    assert bins[2].counts[histogram.END] == 1
    assert sum(item.total for item in bins) == 3, "无分数的物品被排除"


def test_render_text_marks_the_gate_on_its_bin() -> None:
    """门槛线挂在它的成本所在那档的行尾，不在别的档。"""
    dims = {"a": histogram.EARTH}
    rows = [_row("a", score) for score in range(4)]
    bins = histogram.build_bins(rows, dims)
    meta = histogram.Meta(pack="p", items=4, scored=4)
    # 0.2 TU → 刚好是 score 2 档的中心（0.1 × 2^(2/2)）
    text = histogram.render_text(
        bins, [histogram.Mark(label="下界入口", cost=1.4, color="#000")], meta
    )
    assert text.count("下界入口") == 1, "只挂在一档上"
    marked = next(line for line in text.splitlines() if "下界入口" in line)
    assert marked.lstrip().startswith("2 "), f"挂错了档：{marked}"
    assert "下界入口 1.40 TU" in marked


def test_cost_bins_are_log2_and_skip_empty() -> None:
    """代价箱按 log2 切（每翻倍 per_octave 箱），默认略去空箱。"""
    dims = {"a": histogram.EARTH, "b": histogram.NETHER}
    rows = [
        _row("a", 0, 0.75),
        _row("b", 0, 3.0),
    ]
    bins = histogram.build_cost_bins(rows, dims, per_octave=2)
    assert len(bins) == 2, "中间的空箱被略去"
    assert bins[0].low == pytest.approx(2 ** -0.5)
    assert bins[0].high == pytest.approx(1.0)
    assert bins[1].low == pytest.approx(2 ** 1.5)
    assert bins[1].high == pytest.approx(4.0)
    assert bins[0].counts[histogram.EARTH] == 1
    assert bins[1].counts[histogram.NETHER] == 1


def test_cost_bins_drop_unscored_rows() -> None:
    """没有整次成本的物品不进直方图，也不会凭空产生空箱。"""
    bins = histogram.build_cost_bins(
        [_row("a", None, None), _row("b", None, 0)], {"a": histogram.EARTH}, per_octave=2
    )
    assert bins == []


def test_svg_stacks_dimensions_in_one_bar() -> None:
    """三个维度叠在同一根柱子上：x 相同，高度相加。"""
    dims = {
        "a": histogram.EARTH,
        "b": histogram.NETHER,
        "c": histogram.END,
    }
    rows = [_row("a", 0, 1.5), _row("b", 0, 1.5), _row("c", 0, 1.5)]
    bins = histogram.build_cost_bins(rows, dims, per_octave=2)
    meta = histogram.Meta(pack="p", items=3, scored=3, axis="cost")
    svg = histogram.render_svg(bins, [], meta)
    assert svg.count("<rect") == 3, "三个维度各一段"
    xs = re.findall(r'<rect x="([\d.]+)"', svg)
    assert len(set(xs)) == 1, "同一根柱子"
    for color in histogram.DIM_COLOR.values():
        assert color in svg


def test_gate_line_lands_inside_its_bin_when_empty_bins_are_skipped() -> None:
    """空箱略去后，门槛线要按所属箱的箱内比例定位，不能按全局 log2 换算。"""
    rows = [_row("a", 0, 1.5), _row("b", 0, 8.5)]
    dims = {"a": histogram.EARTH, "b": histogram.EARTH}
    bins = histogram.build_cost_bins(rows, dims, per_octave=1)
    assert [round(item.low) for item in bins] == [1, 8], "中间空箱已被跳过"
    meta = histogram.Meta(pack="p", items=2, scored=2, axis="cost", per_octave=1)
    svg = histogram.render_svg(
        bins,
        [histogram.Mark(label="门槛", cost=8.5, color="#123456")],
        meta,
    )
    match = re.search(r'x1="([\d.]+)" y1="50"', svg)
    assert match is not None
    # 两箱：step = (1180-78-30)/2 = 536；第二箱内 frac = 0.0875
    want = 78 + (1 + 0.0875) * 536
    assert float(match.group(1)) == pytest.approx(want, abs=2.0)


def test_bars_and_gate_lines_share_the_same_x_axis() -> None:
    """柱子与门槛线必须用同一套换算：成本落在箱内对数中点时，线穿过柱心。"""
    bins = histogram.build_cost_bins(
        [_row("a", 0, 1.5)], {"a": histogram.EARTH}, per_octave=1
    )
    assert len(bins) == 1 and bins[0].low == 1.0 and bins[0].high == 2.0
    meta = histogram.Meta(pack="p", items=1, scored=1, axis="cost", per_octave=1)
    svg = histogram.render_svg(
        bins,
        [histogram.Mark(label="门槛", cost=math.sqrt(2), color="#123456")],
        meta,
    )
    rect = re.search(r'<rect x="([\d.]+)" y="[^"]+" width="([\d.]+)"', svg)
    line = re.search(r'<line x1="([\d.]+)"[^>]*stroke="#123456"', svg)
    assert rect is not None and line is not None
    bar_center = float(rect.group(1)) + float(rect.group(2)) / 2
    assert float(line.group(1)) == pytest.approx(bar_center, abs=0.2)


def test_render_html_is_self_contained() -> None:
    """HTML 不引用外部资源，且把两个维度都画进 SVG。"""
    dims = {"a": histogram.EARTH, "b": histogram.END}
    rows = [_row("a", 1), _row("b", 5)]
    bins = histogram.build_bins(rows, dims)
    meta = histogram.Meta(pack="26.3", items=2, scored=2)
    marks = [
        histogram.Mark(label="下界入口", cost=1.4, color="#7b1f14"),
        histogram.Mark(label="末地入口", cost=2.8, color="#7a5c1f"),
    ]
    page = histogram.render_html(bins, marks, meta)
    assert page.startswith("<!DOCTYPE html>")
    assert 'charset="utf-8"' in page
    assert "<svg" in page
    assert "http://" not in page and "https://" not in page, "不能引用外部资源"
    assert histogram.DIM_COLOR[histogram.EARTH] in page
    assert histogram.DIM_COLOR[histogram.END] in page
    assert "下界入口 1.40 TU" in page, "竖线要带标签"


def test_render_html_without_any_priced_item() -> None:
    """一件都算不出时也要能出页面，不能除以零。"""
    meta = histogram.Meta(pack="p", items=2, scored=0, axis="cost")
    page = histogram.render_html([], [], meta)
    assert "2 件算不出" in page


# ------------------------------------------------------ 分维度 / 叠加 / 细档标度


def _mixed_bins():
    """两个成本箱：主世界各 1 件；下界与末地只在 `[4, 8)` 那箱。"""
    dims = {"a": histogram.EARTH, "a2": histogram.EARTH,
            "b": histogram.NETHER, "c": histogram.END}
    rows = [
        _row("a", 0, 4.0),
        _row("a2", 0, 1.5),
        _row("b", 0, 4.0),
        _row("c", 0, 4.0),
    ]
    return histogram.build_cost_bins(rows, dims, per_octave=1)


def test_tier_marks_are_overworld_ruler_boundaries() -> None:
    """细档虚线标度列主世界 N 档边界，并自然延伸到 >N 档（没有 SABCD）。"""
    scale = units.TierScale.from_reference(100.0, 8)
    marks = histogram.tier_marks(scale, max_cost=800.0)
    # 第 2 档开始列：100/128、100/64 ... 50、100（第 9 档边界 = 参考尺上界）
    assert [mark.tier for mark in marks] == list(range(2, 13))
    assert marks[0].low == pytest.approx(100.0 / 128)
    assert marks[6].low == pytest.approx(50.0), "第 8 档下界（主世界最后一档）"
    assert marks[7].low == pytest.approx(100.0), "超过 N 档后继续 ×2"
    assert marks[-1].low == pytest.approx(800.0), "第 12 档下界"
    assert all(not hasattr(mark, "band") for mark in marks)


def test_overlay_bars_are_overlaid_not_stacked() -> None:
    """叠加图的柱都从同一基线长出来（叠放），不是堆叠。"""
    bins = _mixed_bins()
    meta = histogram.Meta(pack="p", items=4, scored=4, axis="cost", per_octave=1)
    svg = histogram.render_overlay_svg(bins, [], meta)
    rects = re.findall(
        r'<rect class="bar overlay-bar" data-dim="(\w+)" x="([\d.]+)" '
        r'y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"',
        svg,
    )
    # 主世界 2 根（两箱各 1 件）+ 下界 1 + 末地 1
    assert len(rects) == 4
    assert {dim for dim, *_ in rects} == {
        histogram.EARTH, histogram.NETHER, histogram.END,
    }
    baseline = histogram._FOCUS_HEIGHT - histogram._FOCUS_BOTTOM
    for _, _x, y, _w, height in rects:
        assert float(y) + float(height) == pytest.approx(baseline, abs=0.3), (
            "叠加图的柱都从同一基线长出来，不是堆叠"
        )
    # 按件数（不归一化）：同一箱里三个维度各 1 件，柱高相同
    groups: dict[str, dict[str, float]] = {}
    for dim, x, _y, _w, height in rects:
        groups.setdefault(x, {})[dim] = float(height)
    assert len(groups) == 2
    multi = next(group for group in groups.values() if len(group) == 3)
    assert multi[histogram.EARTH] == pytest.approx(multi[histogram.NETHER])
    assert multi[histogram.EARTH] == pytest.approx(multi[histogram.END])
    assert not re.search(r'font-size="12">[^<]*%', svg), "纵轴网格标签不应带百分号"
    assert "件" in svg


def test_overlay_and_dimension_charts_draw_envelopes_and_tier_ticks() -> None:
    bins = _mixed_bins()
    scale = units.TierScale.from_reference(4.0, 2)
    meta = histogram.Meta(
        pack="p",
        items=4,
        scored=4,
        axis="cost",
        per_octave=1,
        tiers=histogram.tier_marks(scale, max_cost=8.0),
        tier_note="主世界参考尺",
    )
    overlay = histogram.render_overlay_svg(bins, [], meta)
    assert overlay.count('class="envelope"') == 3, "每个维度一条包络线"
    assert overlay.count('class="tier-tick"') == 3, "落在图内的细档边界"

    earth = histogram.render_dimension_svg(bins, histogram.EARTH, [], meta)
    assert earth.count('class="envelope"') == 1
    assert earth.count('class="tier-tick"') == 3
    assert earth.count('class="bar"') == 2
    assert histogram.DIM_COLOR[histogram.NETHER] not in earth
    assert histogram.DIM_LINE_COLOR[histogram.EARTH] in earth


def test_render_html_contains_overlay_and_three_dimension_charts() -> None:
    bins = _mixed_bins()
    scale = units.TierScale.from_reference(4.0, 2)
    meta = histogram.Meta(
        pack="p",
        items=4,
        scored=4,
        axis="cost",
        per_octave=1,
        tiers=histogram.tier_marks(scale, max_cost=8.0),
        tier_note="细档标度取主世界参考尺",
    )
    page = histogram.render_html(bins, [], meta)
    assert page.count("<svg") == 4, "1 张叠加图 + 3 张分维度图"
    assert page.count('class="envelope"') == 6, "叠加 3 条 + 每张独立图 1 条"
    assert "细档标度取主世界参考尺" in page
    for dim in histogram.DIMENSIONS:
        assert histogram.DIM_COLOR[dim] in page

