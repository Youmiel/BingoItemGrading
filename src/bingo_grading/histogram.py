"""难度直方图：把全库成本分布画出来，并标出「下界 / 末地门口」在哪。

给 `bg grade` 用。主要输出：

- `render_text`：终端 ASCII 版，一行一箱，条形按主导维度上色字符；
- `render_html`：自包含 HTML，含
  * 一张三维叠加图（柱子**叠放**不堆叠，纵轴为件数）；
  * 主世界 / 下界 / 末地三张独立直方图；
  * 每个维度一条包络线；
  * 坐标轴上的细档虚线标度（主世界参考尺划 N 档、之后 ×2 自然延伸；
    不再做 SABCD 合并），粗彩色虚线是当前下界 / 末地入口成本。

**横轴是整次成本的对数箱**（每翻倍 `per_octave` 箱，默认 4）；旧版的 `score` 轴
（每 1 分 = 成本 ×√2）仍保留在 `render_svg` 等接口里。

维度归属不是看物品"通常在哪拿"，而是看**能不能不用那道门拿到**：
`solve.unreachable_without(nether_access)` 给出「不用下界就拿不到」的物品集
（AND-OR 图上的最小可达集不动点）。于是「铁锭」算主世界（挖矿也能得，猪灵交易
只是备选），「远古残骸」算下界，「鞘翅」算末地。这比按结构位置硬编码可靠：
多一条主世界来源就能自动改判。
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field

from .plan.solve import unreachable_without
from .tiering import NETHER_ACCESS, THE_END_ACCESS
from .units import SECONDS_PER_TU, TierScale, score_bounds, score_of_cost

EARTH = "earth"
NETHER = "nether"
END = "end"

DIMENSIONS = (EARTH, NETHER, END)
DIM_LABEL = {EARTH: "主世界", NETHER: "下界后", END: "末地后"}
DIM_COLOR = {EARTH: "#3aa757", NETHER: "#c0392b", END: "#c8b07a"}
# 终端版用的填充字符：主世界实心、下界斜纹、末地下半块。
# 只能用 GBK 装得下的字符——Windows 控制台默认 cp936，`▒` / `⟵` 这类
# 会直接抛 UnicodeEncodeError 把命令弄挂。实测 `█` `▓` `▄` 都安全。
DIM_CHAR = {EARTH: "█", NETHER: "▓", END: "▄"}

# 要画成竖线的门槛：`(能力名, 图例标签, 线色)`。线色比柱色深，压得住背景。
GATES = (
    (NETHER_ACCESS, "下界入口", "#7b1f14"),
    (THE_END_ACCESS, "末地入口", "#7a5c1f"),
)


@dataclass(frozen=True)
class Mark:
    """一条竖线：某个门槛的代价。"""

    label: str
    cost: float
    color: str

    @property
    def score(self) -> float:
        """成本落在横轴的哪个位置（连续分值，不是取整后的档位）。"""
        return score_of_cost(self.cost) if self.cost > 0 else 0.0


@dataclass(frozen=True)
class Bin:
    """一个分数档：三个维度各多少件。"""

    score: int
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def low(self) -> float:
        """这一档的整次成本下界（TU）。0 档按 0 处理。"""
        return 0.0 if self.score == 0 else score_bounds(self.score)[0]

    @property
    def high(self) -> float:
        return score_bounds(self.score)[1]


@dataclass(frozen=True)
class CostBin:
    """一个代价箱：`[low, high)`，按维度计数。

    横轴是**原始整次成本**（TU）的对数箱，不经过 `score` 换算——档位算法
    还在重定，直方图不该依赖它。每翻倍分 `per_octave` 箱（默认 4，即 ×1.19）。
    """

    low: float
    high: float
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass(frozen=True)
class TierMark:
    """细分等级的一条边界（细档 `tier` 的下界）。

    档位是主世界参考尺的连续细档（1..N 主世界，>N 自然延伸），不再做 SABCD 合并。
    """

    tier: int
    low: float


@dataclass(frozen=True)
class Meta:
    """报告头：数据从哪来、总共多少件。"""

    pack: str
    items: int
    scored: int
    demand: float = 1.0
    axis: str = "score"
    per_octave: int = 4
    skip_empty: bool = True
    # 各维度最便宜的物品：`(维度标签, 物品, 整次成本)`。直方图的柱子按区间计数，
    # 同箱内的物品无法与门槛线比较，这个表给出精确值。
    lowest: tuple[tuple[str, str, float], ...] = ()
    # 细档边界的虚线标度（细档下界，不是 SABCD 合并边界）。
    tiers: tuple[TierMark, ...] = ()
    # 说明标度来自哪里（冻结基线 / 用户显式指定）。
    tier_note: str = ""

    @property
    def unscored(self) -> int:
        return self.items - self.scored


def tier_marks(
    scale: TierScale, max_cost: float | None = None
) -> tuple[TierMark, ...]:
    """细档边界 → 坐标轴上的虚线标度（跳过第 1 档的 0 下界）。

    `max_cost` 给定时只列到能覆盖它的档位（避免无限阶梯列不完）。
    """
    if max_cost is not None and (
        not isinstance(max_cost, (int, float))
        or not math.isfinite(max_cost)
        or max_cost <= 0
    ):
        max_cost = None
    if max_cost is None:
        # 没有上限时列到主世界档数翻一倍（默认参考尺下已远超全库最大成本）。
        max_cost = scale.bounds_of_tier(scale.overworld_tiers * 2)[1]
    upper = scale.tier_of(max_cost)
    marks: list[TierMark] = []
    for tier in range(2, upper + 1):
        low = scale.bounds_of_tier(tier)[0]
        if not math.isfinite(low) or low <= 0:
            continue
        marks.append(TierMark(tier=tier, low=low))
    return tuple(marks)


def classify(actionset) -> dict[str, str]:
    """物品 → 它最早能在哪个维度拿到（`earth` / `nether` / `end`）。

    末地本身要过下界（烈焰粉），所以「必须末地」是「必须下界」的子集，
    判断顺序不能反。
    """
    producers: dict[str, list] = {}
    for action in actionset.actions:
        for item in action.yields:
            producers.setdefault(item, []).append(action)
    blocked_by_end = unreachable_without(THE_END_ACCESS, producers)
    blocked_by_nether = unreachable_without(NETHER_ACCESS, producers)
    out: dict[str, str] = {}
    for item in producers:
        if item in blocked_by_end:
            out[item] = END
        elif item in blocked_by_nether:
            out[item] = NETHER
        else:
            out[item] = EARTH
    return out


def build_bins(rows, dimensions: dict[str, str]) -> list[Bin]:
    """按 `score` 分档，每档清点三个维度各多少件。

    没有分数的物品（算不出可行路线）不进直方图，`Meta.unscored` 单独报。
    """
    tally: dict[int, dict[str, int]] = {}
    for row in rows:
        if row.score is None:
            continue
        bucket = tally.setdefault(row.score, {key: 0 for key in DIMENSIONS})
        bucket[dimensions.get(row.item, EARTH)] += 1
    if not tally:
        return []
    empty = {key: 0 for key in DIMENSIONS}
    return [
        Bin(score=score, counts=tally.get(score, empty))
        for score in range(max(tally) + 1)
    ]


def _bounds_of_index(index: int, per_octave: int) -> tuple[float, float]:
    return 2 ** (index / per_octave), 2 ** ((index + 1) / per_octave)


def _bin_of(cost: float, per_octave: int) -> int:
    """成本 → 箱序号（每翻倍 `per_octave` 箱）。"""
    return math.floor(math.log2(cost) * per_octave)


def build_cost_bins(
    rows,
    dimensions: dict[str, str],
    *,
    per_octave: int = 4,
    skip_empty: bool = True,
) -> list[CostBin]:
    """按**整次成本**的对数箱清点：每翻倍分 `per_octave` 箱（默认 4，即 ×1.19）。

    默认略去空箱：1413 件铺在对数轴上时，空箱会把主分布挤到左边、柱子细到看不清；
    每个箱的区间写在横轴上，所以跳过不影响读图。
    没有整次成本的物品不进直方图（`Meta.unscored` 单独报）。
    """
    if per_octave < 1:
        raise ValueError(f"per_octave 必须是正整数，收到 {per_octave!r}")
    tally: dict[int, dict[str, int]] = {}
    for row in rows:
        cost = row.whole_cost_tu
        if cost is None or not math.isfinite(cost) or cost <= 0:
            continue
        index = _bin_of(cost, per_octave)
        bucket = tally.setdefault(index, {key: 0 for key in DIMENSIONS})
        bucket[dimensions.get(row.item, EARTH)] += 1
    if not tally:
        return []
    out: list[CostBin] = []
    for index in range(min(tally), max(tally) + 1):
        counts = tally.get(index) or {key: 0 for key in DIMENSIONS}
        if skip_empty and not any(counts.values()):
            continue
        low, high = _bounds_of_index(index, per_octave)
        out.append(CostBin(low=low, high=high, counts=counts))
    return out


def totals(bins: list[Bin] | list[CostBin]) -> dict[str, int]:
    out = {key: 0 for key in DIMENSIONS}
    for item in bins:
        for key in DIMENSIONS:
            out[key] += item.counts.get(key, 0)
    return out


# ---------------------------------------------------------------- 终端版


def _split(counts: dict[str, int], width: int) -> list[int]:
    """把 `width` 个字符按三个维度的件数比例切开，余数按小数部分分配。"""
    total = sum(counts.get(key, 0) for key in DIMENSIONS)
    if total <= 0 or width <= 0:
        return [0, 0, 0]
    raw = [counts.get(key, 0) / total * width for key in DIMENSIONS]
    parts = [int(value) for value in raw]
    left = width - sum(parts)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - parts[i], reverse=True)
    for index in order[: max(0, left)]:
        parts[index] += 1
    return parts


def _fmt_tu(value: float) -> str:
    """箱边界的人读格式：小数位随量级收，避免 0.5000000001 这种噪声。"""
    if value >= 100:
        return f"{value:.0f}"
    if value >= 10:
        return f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{value:.2f}".rstrip("0").rstrip(".")


def render_text(bins: list[Bin] | list[CostBin], marks: list[Mark], meta: Meta, *, width: int = 36) -> str:
    """终端直方图：一行一箱，条形用维度字符拼，门槛线挂在对应箱的行尾。

    `meta.axis="cost"` 时横轴是整次成本的对数箱，否则沿用旧的分数档。
    """
    if not bins:
        return "（没有可统计的物品）"
    biggest = max(item.total for item in bins)
    per_dim = totals(bins)
    cost_axis = meta.axis == "cost"
    title = "代价分布" if cost_axis else "难度分布"
    lines = [
        f"{title} · {meta.pack} · {meta.items} 件"
        f"（有分数 {meta.scored}，算不出 {meta.unscored}）",
        "",
        f"{'箱':>4}  {'整次成本':<16}{'条形':<{width}}  {'合计':>5}  "
        f"{'主世界':>5}{'下界':>5}{'末地':>5}",
    ]
    for index, item in enumerate(bins):
        span = width if biggest <= 0 else max(1 if item.total else 0, round(item.total / biggest * width))
        parts = _split(item.counts, span)
        bar = "".join(
            DIM_CHAR[key] * parts[slot] for slot, key in enumerate(DIMENSIONS)
        )
        if cost_axis:
            span_text = f"{_fmt_tu(item.low)}~{_fmt_tu(item.high)}"
            lead = f"{index:>4}"
        else:
            span_text = (
                f"<{item.high:.2f}"
                if item.score == 0
                else f"{item.low:.2f}~{item.high:.2f}"
            )
            lead = f"{item.score:>4}"
        tail = ""
        for mark in marks:
            hit = (
                item.low <= mark.cost < item.high
                if cost_axis
                else item.score - 0.5 <= mark.score < item.score + 0.5
            )
            if hit:
                tail = f"   <-- {mark.label} {mark.cost:.2f} TU"
                break
        lines.append(
            f"{lead}  {span_text:<16}{bar:<{width}}  {item.total:>5}  "
            f"{item.counts.get(EARTH, 0):>5}{item.counts.get(NETHER, 0):>5}"
            f"{item.counts.get(END, 0):>5}{tail}"
        )
    lines.append("")
    lines.append(
        "图例  "
        + "  ".join(
            f"{DIM_CHAR[key]} {DIM_LABEL[key]} {per_dim[key]}"
            for key in DIMENSIONS
        )
        + "    <-- 该箱内有一条门槛线"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- HTML 版


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


@dataclass(frozen=True)
class _XAxis:
    """直方图横坐标的唯一换算入口：柱子、标签、门槛线都走这里。

    横轴是「非空箱序列」：每个箱占一个 `step`，按箱序号定位。成本值必须先
    映射到所属箱、再按箱内对数比例插值——空箱略去后直接用全局 log2 会偏若干档。
    分数轴（旧的 `Bin`）每个档同样占一个 `step`，命中值落在档中心。
    """

    left: float
    step: float
    cost_bins: tuple[CostBin, ...] = ()

    def x(self, position: float) -> float:
        """箱序号单位的连续坐标 → SVG x。"""
        return self.left + position * self.step

    def bin_left(self, index: int) -> float:
        return self.x(index)

    def bin_center(self, index: int) -> float:
        return self.x(index + 0.5)

    def at_cost(self, cost: float) -> float | None:
        """成本 → SVG x；不在任何箱内时返回 `None`。"""
        for index, item in enumerate(self.cost_bins):
            if item.low <= cost < item.high:
                span = math.log2(item.high) - math.log2(item.low)
                frac = (math.log2(cost) - math.log2(item.low)) / span
                return self.x(index + frac)
        return None

    def edge_at_cost(self, cost: float) -> float | None:
        """成本 → SVG x；也接受落在被跳过的空箱间隙里的成本。

        细档边界不一定是某个可见箱的左边界（空箱略去后 x 轴按可见箱排布），
        落在间隙里的边界画在下一个可见箱的左缘（= 上一个可见箱的右缘）。
        """
        if not self.cost_bins:
            return None
        if cost < self.cost_bins[0].low or cost > self.cost_bins[-1].high:
            return None
        for index, item in enumerate(self.cost_bins):
            if item.low <= cost < item.high:
                span = math.log2(item.high) - math.log2(item.low)
                frac = (math.log2(cost) - math.log2(item.low)) / span
                return self.x(index + frac)
            if item.high <= cost <= item.high + 1e-9:
                return self.x(index + 1)
        for index, item in enumerate(self.cost_bins):
            if item.low > cost:
                return self.x(index)
        return None

    def at_score(self, score: float) -> float:
        return self.x(score + 0.5)


def render_svg(
    bins: list[Bin] | list[CostBin], marks: list[Mark], meta: Meta, *, width: int = 1180
) -> str:
    """堆积柱状 SVG：每箱一根柱，三个维度自下而上堆叠，竖线是门槛代价。

    `meta.axis="cost"` 时横轴是整次成本的对数箱，否则沿用分数档。
    """
    if not bins:
        return ""
    rows = len(bins)
    top, bottom = 64, 150
    left, right = 78, 30
    height = 680
    plot_w = width - left - right
    plot_h = height - top - bottom
    step = plot_w / rows
    bar_w = step * 0.82
    biggest = max(item.total for item in bins)
    # 顶部留 8% 空隙，否则 495/500 的柱子看起来是贴着顶的。
    ceiling = max(10, math.ceil(biggest * 1.08 / 50) * 50)
    cost_axis = meta.axis == "cost"
    label_every = 1 if rows <= 14 else 2

    def y(value: float) -> float:
        return top + plot_h * (1 - value / ceiling)

    axis = _XAxis(
        left=left, step=step, cost_bins=tuple(bins) if cost_axis else ()
    )

    parts: list[str] = []
    # 横向网格
    ticks = 5
    for index in range(ticks + 1):
        value = ceiling * index / ticks
        line_y = y(value)
        parts.append(
            f'<line x1="{left}" y1="{line_y:.1f}" x2="{left + plot_w}" '
            f'y2="{line_y:.1f}" stroke="#e6e8eb" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 10}" y="{line_y + 4:.1f}" text-anchor="end" '
            f'fill="#8a9099" font-size="12">{value:.0f}</text>'
        )

    # 每箱一根柱：三个维度自下而上堆叠。
    for index, item in enumerate(bins):
        base = axis.bin_left(index) + (step - bar_w) / 2
        detail = (
            f'{_fmt_tu(item.low)}~{_fmt_tu(item.high)} TU：共 {item.total} 件'
            f'（主世界 {item.counts.get(EARTH, 0)}、'
            f'下界后 {item.counts.get(NETHER, 0)}、'
            f'末地后 {item.counts.get(END, 0)}）'
        )
        parts.append(f"<g><title>{_esc(detail)}</title>")
        cursor = 0
        for dim in DIMENSIONS:
            count = item.counts.get(dim, 0)
            if count <= 0:
                continue
            high = y(cursor + count)
            low = y(cursor)
            parts.append(
                f'<rect x="{base:.1f}" y="{high:.1f}" width="{bar_w:.1f}" '
                f'height="{low - high:.1f}" fill="{DIM_COLOR[dim]}" '
                f'stroke="#ffffff" stroke-width="0.5"/>'
            )
            cursor += count
        if item.total >= biggest * 0.06 and bar_w >= 6:
            parts.append(
                f'<text x="{base + bar_w / 2:.1f}" y="{y(item.total) + 12:.1f}" '
                f'text-anchor="middle" fill="#33383d" font-size="10" '
                f'font-weight="600">{item.total}</text>'
            )
        parts.append("</g>")

        # 横轴：对数箱较密，隔箱标；上行写箱上界，下面是时长。
        if index % label_every:
            continue
        center = axis.bin_center(index)
        if cost_axis:
            parts.append(
                f'<text x="{center:.1f}" y="{top + plot_h + 22}" text-anchor="middle" '
                f'fill="#33383d" font-size="12" font-weight="600">'
                f'≤{_fmt_tu(item.high)}</text>'
            )
            parts.append(
                f'<text x="{center:.1f}" y="{top + plot_h + 38}" text-anchor="middle" '
                f'fill="#a5abb2" font-size="10">{_duration(item.high)}</text>'
            )
        else:
            parts.append(
                f'<text x="{center:.1f}" y="{top + plot_h + 24}" text-anchor="middle" '
                f'fill="#33383d" font-size="13" font-weight="600">{item.score}</text>'
            )
            span = f"&lt;{item.high:.2f}" if item.score == 0 else f"{item.low:.2f}~{item.high:.2f}"
            parts.append(
                f'<text x="{center:.1f}" y="{top + plot_h + 41}" text-anchor="middle" '
                f'fill="#8a9099" font-size="10">{span}</text>'
            )
            parts.append(
                f'<text x="{center:.1f}" y="{top + plot_h + 56}" text-anchor="middle" '
                f'fill="#a5abb2" font-size="10">{_duration(item.high)}</text>'
            )

    # 门槛竖线：成本轴按 log2 连续定位，分数轴按档中心定位。
    for mark in marks:
        if cost_axis:
            line_x = axis.at_cost(mark.cost)
            if line_x is None:
                continue
        else:
            if not (bins[0].score - 0.5 <= mark.score <= bins[-1].score + 0.5):
                continue
            line_x = axis.at_score(mark.score)
        parts.append(
            f'<line x1="{line_x:.1f}" y1="{top - 14}" x2="{line_x:.1f}" '
            f'y2="{top + plot_h}" stroke="{mark.color}" stroke-width="2" '
            f'stroke-dasharray="7 4"/>'
        )
        parts.append(
            f'<text x="{line_x + 6:.1f}" y="{top - 20}" fill="{mark.color}" '
            f'font-size="12" font-weight="600">{_esc(mark.label)} '
            f'{mark.cost:.2f} TU</text>'
        )

    axis_y = top + plot_h
    parts.append(
        f'<line x1="{left}" y1="{axis_y}" x2="{left + plot_w}" y2="{axis_y}" '
        f'stroke="#c6ccd2" stroke-width="1.5"/>'
    )
    if cost_axis:
        axis_note = (
            "整次成本（TU，对数刻度：每箱 ×"
            f"{2 ** (1 / meta.per_octave):.2f}）"
            "　·　上行是箱上界　·　下行是约合时长"
        )
    else:
        axis_note = (
            "分数（每 1 分 = 成本 ×√2，每 2 分翻倍）"
            "　·　下行是整次成本区间　·　最下行是约合时长"
        )
    parts.append(
        f'<text x="{left}" y="{top + plot_h + 82}" fill="#33383d" '
        f'font-size="12" font-weight="600">{axis_note}</text>'
    )
    parts.append(
        f"<title>{'代价分布直方图' if cost_axis else '难度分布直方图'}</title>"
    )
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet" '
        f'font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\','
        f'\'Microsoft YaHei\',sans-serif" role="img">'
        + "".join(parts)
        + "</svg>"
    )


def _duration(tu: float) -> str:
    """TU → 人读时长。口径直接取 `units.SECONDS_PER_TU`，不在这里另存一份。"""
    seconds = tu * SECONDS_PER_TU
    if seconds < 60:
        return f"{seconds:.0f} 秒"
    minutes = seconds / 60
    if minutes < 60:
        return f"{minutes:.0f} 分"
    return f"{minutes / 60:.1f} 小时"


# ------------------------------------------------------------ 分维度 / 叠加图

# 新图布局常量（与旧 render_svg 同边距口径：改版式时两边一起看）。
_FOCUS_WIDTH = 1180
_FOCUS_HEIGHT = 660
_FOCUS_TOP = 64
_FOCUS_BOTTOM = 140
_FOCUS_LEFT = 78
_FOCUS_RIGHT = 30
_TICKS = 5

# 包络线取维度色的深色版，压在同色柱子上也能看清。
DIM_LINE_COLOR = {EARTH: "#1d6b33", NETHER: "#7b1f14", END: "#8a7434"}
TIER_LINE_COLOR = "#b6bdc4"
TIER_TEXT_COLOR = "#8a9099"


@dataclass(frozen=True)
class _Panel:
    """三张独立图与叠加图共用的画布几何。"""

    width: float
    height: float
    left: float
    top: float
    plot_w: float
    plot_h: float
    step: float
    bar_w: float
    ceiling: float
    axis_y: float


def _nice_step(raw: float) -> float:
    """纵轴刻度步长取 1/1.5/2/2.5/3/4/5/6/8/10 × 10^k 里最小的够用值。"""
    if not math.isfinite(raw) or raw <= 0:
        return 1.0
    exp = 10 ** math.floor(math.log10(raw))
    for mult in (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
        step = mult * exp
        if step >= raw - 1e-12:
            return step
    return 10.0 * exp


def _panel(rows: int, biggest: float) -> _Panel:
    plot_w = _FOCUS_WIDTH - _FOCUS_LEFT - _FOCUS_RIGHT
    plot_h = _FOCUS_HEIGHT - _FOCUS_TOP - _FOCUS_BOTTOM
    step = plot_w / max(rows, 1)
    bar_w = step * 0.82
    target = (biggest * 1.08) if biggest > 0 else 1.0
    tick_step = max(1.0, math.ceil(_nice_step(target / _TICKS)))
    ceiling = tick_step * _TICKS
    return _Panel(
        width=_FOCUS_WIDTH,
        height=_FOCUS_HEIGHT,
        left=_FOCUS_LEFT,
        top=_FOCUS_TOP,
        plot_w=plot_w,
        plot_h=plot_h,
        step=step,
        bar_w=bar_w,
        ceiling=ceiling,
        axis_y=_FOCUS_HEIGHT - _FOCUS_BOTTOM,
    )


def _y_fn(panel: _Panel):
    def y(value: float) -> float:
        return panel.top + panel.plot_h * (1 - value / panel.ceiling)

    return y


def _svg_open(width: float, height: float) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet" '
        f'font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\','
        f'\'Microsoft YaHei\',sans-serif" role="img">'
    )


def _draw_grid(parts: list[str], panel: _Panel, *, percent: bool = False) -> None:
    for index in range(_TICKS + 1):
        value = panel.ceiling * index / _TICKS
        line_y = panel.top + panel.plot_h * (1 - value / panel.ceiling)
        parts.append(
            f'<line x1="{panel.left}" y1="{line_y:.1f}" '
            f'x2="{panel.left + panel.plot_w}" y2="{line_y:.1f}" '
            f'stroke="#e6e8eb" stroke-width="1"/>'
        )
        label = f"{value:.0f}%" if percent else f"{value:.0f}"
        parts.append(
            f'<text x="{panel.left - 10}" y="{line_y + 4:.1f}" text-anchor="end" '
            f'fill="#8a9099" font-size="12">{label}</text>'
        )


def _draw_tier_lines(parts: list[str], axis: _XAxis, meta: Meta, panel: _Panel) -> None:
    """细档边界虚线标度（只画细档，不画 SABCD 合并边界）。

    空箱略去后尾部边界会挤在一起，数字按最小间距避让（线照画）。
    """
    if not meta.tiers or not axis.cost_bins:
        return
    last_top: float | None = None
    last_bottom: float | None = None
    for mark in meta.tiers:
        x = axis.edge_at_cost(mark.low)
        if x is None or x < panel.left - 1 or x > panel.left + panel.plot_w + 1:
            continue
        parts.append(
            f'<line class="tier-tick" x1="{x:.1f}" y1="{panel.top}" x2="{x:.1f}" '
            f'y2="{panel.axis_y}" stroke="{TIER_LINE_COLOR}" stroke-width="1" '
            f'stroke-dasharray="3 5" opacity="0.85"/>'
        )
        parts.append(
            f'<line x1="{x:.1f}" y1="{panel.axis_y}" x2="{x:.1f}" '
            f'y2="{panel.axis_y + 5}" stroke="{TIER_TEXT_COLOR}" stroke-width="1"/>'
        )
        if last_top is None or x - last_top >= 14:
            parts.append(
                f'<text x="{x:.1f}" y="{panel.top - 6}" text-anchor="middle" '
                f'fill="{TIER_TEXT_COLOR}" font-size="10">{mark.tier}</text>'
            )
            last_top = x
        if last_bottom is None or x - last_bottom >= 34:
            parts.append(
                f'<text x="{x:.1f}" y="{panel.axis_y + 62}" text-anchor="middle" '
                f'fill="{TIER_TEXT_COLOR}" font-size="10">{_fmt_tu(mark.low)}</text>'
            )
            last_bottom = x


def _mark_x(axis: _XAxis, mark: Mark, cost_axis: bool, bins) -> float | None:
    if cost_axis:
        return axis.edge_at_cost(mark.cost)
    if not bins:
        return None
    if not (bins[0].score - 0.5 <= mark.score <= bins[-1].score + 0.5):
        return None
    return axis.at_score(mark.score)


def _draw_gate_lines(
    parts: list[str],
    axis: _XAxis,
    marks: list[Mark],
    panel: _Panel,
    *,
    cost_axis: bool,
    bins,
) -> None:
    for mark in marks:
        line_x = _mark_x(axis, mark, cost_axis, bins)
        if line_x is None:
            continue
        parts.append(
            f'<line x1="{line_x:.1f}" y1="{panel.top - 14}" x2="{line_x:.1f}" '
            f'y2="{panel.axis_y}" stroke="{mark.color}" stroke-width="2" '
            f'stroke-dasharray="7 4"/>'
        )
        parts.append(
            f'<text x="{line_x + 6:.1f}" y="{panel.top - 20}" fill="{mark.color}" '
            f'font-size="12" font-weight="600">{_esc(mark.label)} '
            f'{mark.cost:.2f} TU</text>'
        )


def _envelope_path(points: list[tuple[float, float]], top: float, bottom: float) -> str:
    """把各箱的柱顶连成平滑包络线（Catmull-Rom → 三次 Bézier，越界夹到画布内）。"""
    if len(points) < 2:
        return ""

    def clamp(value: float) -> float:
        return min(max(value, top), bottom)

    pts = [(x, clamp(value)) for x, value in points]
    out = [f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"]
    for index in range(len(pts) - 1):
        p0 = pts[index - 1] if index > 0 else pts[index]
        p1 = pts[index]
        p2 = pts[index + 1]
        p3 = pts[index + 2] if index + 2 < len(pts) else p2
        c1 = (
            p1[0] + (p2[0] - p0[0]) / 6,
            clamp(p1[1] + (p2[1] - p0[1]) / 6),
        )
        c2 = (
            p2[0] - (p3[0] - p1[0]) / 6,
            clamp(p2[1] - (p3[1] - p1[1]) / 6),
        )
        out.append(
            f"C {c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} "
            f"{p2[0]:.1f} {p2[1]:.1f}"
        )
    return " ".join(out)


def _axis_base(parts: list[str], panel: _Panel) -> None:
    parts.append(
        f'<line x1="{panel.left}" y1="{panel.axis_y}" '
        f'x2="{panel.left + panel.plot_w}" y2="{panel.axis_y}" '
        f'stroke="#c6ccd2" stroke-width="1.5"/>'
    )


def _bin_labels(
    parts: list[str],
    bins: list[Bin] | list[CostBin],
    axis: _XAxis,
    panel: _Panel,
    *,
    cost_axis: bool,
    label_every: int,
) -> None:
    for index, item in enumerate(bins):
        if index % label_every:
            continue
        center = axis.bin_center(index)
        if cost_axis:
            parts.append(
                f'<text x="{center:.1f}" y="{panel.axis_y + 22}" text-anchor="middle" '
                f'fill="#33383d" font-size="12" font-weight="600">'
                f'≤{_fmt_tu(item.high)}</text>'
            )
            parts.append(
                f'<text x="{center:.1f}" y="{panel.axis_y + 38}" text-anchor="middle" '
                f'fill="#a5abb2" font-size="10">{_duration(item.high)}</text>'
            )
        else:
            parts.append(
                f'<text x="{center:.1f}" y="{panel.axis_y + 24}" text-anchor="middle" '
                f'fill="#33383d" font-size="13" font-weight="600">{item.score}</text>'
            )
            span = (
                f"&lt;{item.high:.2f}"
                if item.score == 0
                else f"{item.low:.2f}~{item.high:.2f}"
            )
            parts.append(
                f'<text x="{center:.1f}" y="{panel.axis_y + 41}" text-anchor="middle" '
                f'fill="#8a9099" font-size="10">{span}</text>'
            )
            parts.append(
                f'<text x="{center:.1f}" y="{panel.axis_y + 56}" text-anchor="middle" '
                f'fill="#a5abb2" font-size="10">{_duration(item.high)}</text>'
            )


def _axis_note(parts: list[str], panel: _Panel, meta: Meta, *, cost_axis: bool) -> None:
    if cost_axis:
        text = (
            "整次成本（TU，对数刻度：每箱 ×"
            f"{2 ** (1 / meta.per_octave):.2f}）　·　上行=箱上界　中行=约合时长　·　"
            "下方虚线刻度=细分等级边界（细档，不是 SABCD）"
        )
    else:
        text = "分数（每 1 分 = 成本 ×√2，每 2 分翻倍）　·　虚线刻度=细分等级边界"
    parts.append(
        f'<text x="{panel.left}" y="{panel.axis_y + 84}" fill="#33383d" '
        f'font-size="11" font-weight="600">{_esc(text)}</text>'
    )


def render_dimension_svg(
    bins: list[Bin] | list[CostBin],
    dim: str,
    marks: list[Mark],
    meta: Meta,
) -> str:
    """单个维度的直方图：该维度的柱子 + 包络线 + 细档虚线标度 + 入口门槛线。"""
    if not bins:
        return ""
    counts = [item.counts.get(dim, 0) for item in bins]
    biggest = max(counts) if counts else 0
    if biggest <= 0:
        return ""
    panel = _panel(len(bins), float(biggest))
    cost_axis = meta.axis == "cost"
    axis = _XAxis(
        left=panel.left,
        step=panel.step,
        cost_bins=tuple(bins) if cost_axis else (),
    )
    y = _y_fn(panel)
    parts: list[str] = []
    _draw_grid(parts, panel)
    if cost_axis:
        _draw_tier_lines(parts, axis, meta, panel)
    for index, item in enumerate(bins):
        count = item.counts.get(dim, 0)
        if count <= 0:
            continue
        base = axis.bin_left(index) + (panel.step - panel.bar_w) / 2
        high = y(count)
        low = y(0.0)
        detail = (
            f"{_fmt_tu(item.low)}~{_fmt_tu(item.high)} TU：{DIM_LABEL[dim]} {count} 件"
            if cost_axis
            else f"{item.score} 档：{DIM_LABEL[dim]} {count} 件"
        )
        parts.append(f"<g><title>{_esc(detail)}</title>")
        parts.append(
            f'<rect class="bar" data-dim="{dim}" x="{base:.1f}" y="{high:.1f}" '
            f'width="{panel.bar_w:.1f}" height="{low - high:.1f}" '
            f'fill="{DIM_COLOR[dim]}" fill-opacity="0.88" '
            f'stroke="#ffffff" stroke-width="0.5"/>'
        )
        if count >= biggest * 0.12 and panel.bar_w >= 6:
            parts.append(
                f'<text x="{base + panel.bar_w / 2:.1f}" y="{high + 12:.1f}" '
                f'text-anchor="middle" fill="#33383d" font-size="10" '
                f'font-weight="600">{count}</text>'
            )
        parts.append("</g>")
    points = [(axis.bin_center(index), y(count)) for index, count in enumerate(counts)]
    path = _envelope_path(points, panel.top, panel.axis_y)
    if path:
        parts.append(
            f'<path class="envelope" data-dim="{dim}" d="{path}" fill="none" '
            f'stroke="{DIM_LINE_COLOR[dim]}" stroke-width="2.2" '
            f'stroke-linejoin="round" stroke-linecap="round">'
            f"<title>{_esc(DIM_LABEL[dim])}包络线</title></path>"
        )
    _draw_gate_lines(parts, axis, marks, panel, cost_axis=cost_axis, bins=bins)
    _axis_base(parts, panel)
    label_every = 1 if len(bins) <= 14 else max(2, math.ceil(len(bins) / 18))
    _bin_labels(parts, bins, axis, panel, cost_axis=cost_axis, label_every=label_every)
    _axis_note(parts, panel, meta, cost_axis=cost_axis)
    title = f"{DIM_LABEL[dim]}{'代价' if cost_axis else '难度'}分布直方图"
    parts.append(f"<title>{_esc(title)}</title>")
    return _svg_open(panel.width, panel.height) + "".join(parts) + "</svg>"


def render_overlay_svg(
    bins: list[Bin] | list[CostBin],
    marks: list[Mark],
    meta: Meta,
) -> str:
    """三个维度叠在同一张图上：柱子叠放（半透明、不堆叠），每个维度一条包络线。

    纵轴是**件数**（不归一化）。各维度件数差几十倍（主世界 1377 vs 末地 36）时，
    下界 / 末地的矮柱会贴底；定量对比看下方三张分维度图或悬停提示。
    """
    if not bins:
        return ""
    per_dim = totals(bins)
    counts = {
        dim: [item.counts.get(dim, 0) for item in bins]
        for dim in DIMENSIONS
    }
    biggest = max((max(values) for values in counts.values()), default=0)
    if biggest <= 0:
        return ""
    panel = _panel(len(bins), float(biggest))
    cost_axis = meta.axis == "cost"
    axis = _XAxis(
        left=panel.left,
        step=panel.step,
        cost_bins=tuple(bins) if cost_axis else (),
    )
    y = _y_fn(panel)
    parts: list[str] = []
    _draw_grid(parts, panel)
    if cost_axis:
        _draw_tier_lines(parts, axis, meta, panel)
    for dim in DIMENSIONS:
        values = counts[dim]
        for index, item in enumerate(bins):
            count = values[index]
            if count <= 0:
                continue
            base = axis.bin_left(index) + (panel.step - panel.bar_w) / 2
            high = y(count)
            low = y(0.0)
            detail = (
                f"{_fmt_tu(item.low)}~{_fmt_tu(item.high)} TU：{DIM_LABEL[dim]} {count} 件"
                if cost_axis
                else f"{item.score} 档：{DIM_LABEL[dim]} {count} 件"
            )
            parts.append(f"<g><title>{_esc(detail)}</title>")
            parts.append(
                f'<rect class="bar overlay-bar" data-dim="{dim}" x="{base:.1f}" '
                f'y="{high:.1f}" width="{panel.bar_w:.1f}" '
                f'height="{low - high:.1f}" fill="{DIM_COLOR[dim]}" '
                f'fill-opacity="0.30" stroke="{DIM_COLOR[dim]}" stroke-width="1"/>'
            )
            parts.append("</g>")
    for dim in DIMENSIONS:
        if per_dim.get(dim, 0) <= 0:
            continue
        points = [
            (axis.bin_center(index), y(count))
            for index, count in enumerate(counts[dim])
        ]
        path = _envelope_path(points, panel.top, panel.axis_y)
        if path:
            parts.append(
                f'<path class="envelope" data-dim="{dim}" d="{path}" fill="none" '
                f'stroke="{DIM_LINE_COLOR[dim]}" stroke-width="2.2" '
                f'stroke-linejoin="round" stroke-linecap="round">'
                f"<title>{_esc(DIM_LABEL[dim])}包络线</title></path>"
            )
    _draw_gate_lines(parts, axis, marks, panel, cost_axis=cost_axis, bins=bins)
    _axis_base(parts, panel)
    label_every = 1 if len(bins) <= 14 else max(2, math.ceil(len(bins) / 18))
    _bin_labels(parts, bins, axis, panel, cost_axis=cost_axis, label_every=label_every)
    _axis_note(parts, panel, meta, cost_axis=cost_axis)
    title = (
        "三维代价分布叠加直方图" if cost_axis else "三维难度分布叠加直方图"
    )
    parts.append(f"<title>{_esc(title)}</title>")
    return _svg_open(panel.width, panel.height) + "".join(parts) + "</svg>"


def render_html(bins: list[Bin] | list[CostBin], marks: list[Mark], meta: Meta) -> str:
    """自包含 HTML：叠加图 + 三张分维度图 + 图例 + 门槛/最低表。"""
    per_dim = totals(bins)
    scored = sum(per_dim.values())
    title = "代价分布" if meta.axis == "cost" else "难度分布"
    legend = "".join(
        f'<span class="swatch" style="background:{DIM_COLOR[key]}"></span>'
        f'<span class="legend-label">{_esc(DIM_LABEL[key])}'
        f"<b>{per_dim[key]}</b>"
        f"<i>{per_dim[key] / max(scored, 1):.1%}</i></span>"
        for key in DIMENSIONS
    )
    lines = "".join(
        f"<tr><td>{_esc(mark.label)}</td><td>{mark.cost:.2f} TU</td>"
        f"<td>{_duration(mark.cost)}</td><td>{mark.score:.2f}</td></tr>"
        for mark in marks
    )
    gate_table = (
        f"<table><thead><tr><th>门槛</th><th>整次成本</th><th>约合时长</th>"
        f"<th>诊断分数</th></tr></thead><tbody>{lines}</tbody></table>"
        if lines
        else '<p class="muted">没有算出下界/末地的入口代价。</p>'
    )
    gate_note = (
        "粗彩色虚线 = 进入该维度的<b>当前</b>最低成本；"
        "细灰虚线 = 细分等级边界（细档，非 SABCD 五档），线顶是档号、轴上数字是该档下界成本"
        if meta.axis == "cost"
        else "粗彩色虚线 = 进入该维度的<b>当前</b>最低成本；细灰虚线 = 细分等级边界"
    )
    tier_note = (
        f'<span class="legend-note">{_esc(meta.tier_note)}</span>'
        if meta.tier_note
        else ""
    )
    empty_note = (
        '<span class="legend-note">空箱已略去（横轴写的是每箱的 TU 区间）</span>'
        if meta.skip_empty
        else ""
    )
    overlay = render_overlay_svg(bins, marks, meta)
    cards = []
    for key in DIMENSIONS:
        svg = render_dimension_svg(bins, key, marks, meta)
        cards.append(
            f'<div class="card"><h2>{_esc(DIM_LABEL[key])}'
            f"<span class=\"count\">{per_dim[key]} 件</span></h2>"
            + (svg or '<p class="muted">该维度没有可统计的物品。</p>')
            + "</div>"
        )
    overlay_body = overlay or '<p class="muted">没有可统计的物品。</p>'
    lowest_rows = "".join(
        f"<tr><td>{_esc(label)}</td><td>{_esc(item)}</td><td>{cost:.2f} TU</td>"
        f"<td>{_duration(cost)}</td></tr>"
        for label, item, cost in meta.lowest
    )
    lowest_table = (
        f"<table><thead><tr><th>维度</th><th>最便宜物品</th><th>整次成本</th>"
        f"<th>约合时长</th></tr></thead><tbody>{lowest_rows}</tbody></table>"
        if lowest_rows
        else '<p class="muted">没有维度统计。</p>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{title} · {_esc(meta.pack)}</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ margin: 0; padding: 28px 32px 48px; background: #fbfbfc; color: #22262a;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; }}
h1 {{ font-size: 19px; margin: 0 0 4px; }}
.sub {{ color: #8a9099; font-size: 13px; margin-bottom: 18px; }}
.card {{ background: #fff; border: 1px solid #e6e8eb; border-radius: 10px;
  padding: 18px 20px 10px; box-shadow: 0 1px 2px rgba(16,24,40,.04); }}
.card h2 {{ font-size: 15px; margin: 0 0 6px; }}
.card h2 .count {{ font-weight: 400; color: #8a9099; font-size: 12px; margin-left: 8px; }}
.dims {{ display: grid; grid-template-columns: 1fr; gap: 16px; }}
.legend {{ display: flex; gap: 22px; flex-wrap: wrap; margin: 6px 0 14px; font-size: 13px; }}
.legend-label {{ display: inline-flex; align-items: baseline; gap: 6px; }}
.legend-label b {{ font-size: 15px; }}
.legend-label i {{ color: #8a9099; font-style: normal; font-size: 12px; }}
.legend-note {{ color: #8a9099; font-size: 12px; flex-basis: 100%; }}
.swatch {{ display: inline-block; width: 13px; height: 13px; border-radius: 3px;
  margin-right: 7px; vertical-align: -1px; }}
table {{ border-collapse: collapse; font-size: 13px; margin-top: 6px; }}
th, td {{ text-align: left; padding: 5px 16px 5px 0; border-bottom: 1px solid #eef0f2; }}
th {{ color: #8a9099; font-weight: 600; }}
.muted {{ color: #8a9099; font-size: 13px; }}
h2 {{ font-size: 14px; margin: 22px 0 8px; }}
.note {{ color: #8a9099; font-size: 12px; margin: 10px 4px 6px; }}
</style></head><body>
<h1>{title} · {_esc(meta.pack)}</h1>
<div class="sub">{meta.items} 件物品，其中 {scored} 件算了分数，
{_esc(str(meta.unscored))} 件算不出可行路线（不进直方图）；每件按 {meta.demand:g} 个计。</div>
<div class="card">
  <h2>三维叠加（柱子叠放，不堆叠；纵轴为件数）</h2>
  <div class="legend">{legend}{empty_note}{tier_note}
    <span class="legend-note">{gate_note}</span>
  </div>
  {overlay_body}
  <div class="note">叠加图纵轴为件数。各维度件数差几十倍时矮柱会贴底，定量对比看点下方分维度图或悬停提示。</div>
</div>
<h2>分维度直方图</h2>
<div class="dims">
{''.join(cards)}
</div>
<h2>门槛代价</h2>
{gate_table}
<h2>各维度最低</h2>
{lowest_table}
</body></html>
"""
