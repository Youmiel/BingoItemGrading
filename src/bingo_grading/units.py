"""单位、档位与分数映射。

本文件只管**换算与评分口径**：TU 的定义、以维度入口为锚的细档表、档位系数、
诊断用的连续分数刻度。游戏数据不在这里——方块破坏与熔炼时长、移动倍率、
模型规模、世界事实全部在 `gamedata.py`（那份文件按主题分区）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# **1 TU = 1 秒**。TU 就是秒，不再存第二个“1 TU 等于 7 秒”的换算。
# 移动、挖掘、交互的秒数直接就是成本，日志里的 TU 数字不用心算。
SECONDS_PER_TU = 1.0

# 1 TU 对应的地表直线跑图格数 = 1 秒 × 疾跑速度。
# 实测疾跑 5.612 格/秒（`gamedata.SPRINT_BLOCKS_PER_SECOND`），所以 1 秒跑 5.612 格。
# `tests/test_gamedata.py` 钉住了这个派生关系。
#
# 原先是 100（÷7 秒 = 14.3 格/秒），比疾跑快 2.55 倍，也快过速度 II 药水。
#
# **不再加地形折减**：距离本身取的是「最近结构的直线距离」，实际要绕路、跳障碍，
# 已经偏乐观；而铺路、坐船、跑跳又比纯疾跑快。两个方向相反，取纯疾跑是中性的。
RUN_BLOCKS_PER_TU = 5.612

# 奔跑时 1 格所需的 TU（= 秒）。
TU_PER_BLOCK_RUN = 1.0 / RUN_BLOCKS_PER_TU

# 细档的档距：每上一档成本 ×2。
TIER_RATIO = 2.0
# 主世界参考尺上划的档数 N：第 1..N 档覆盖 `[0, reference)`，之后按 ×2 自然延伸。
OVERWORLD_TIER_COUNT = 8

# `free_coverage` 三档系数。
FREE_COVERAGE: dict[str, float] = {"low": 0.2, "medium": 0.5, "high": 0.8}

# `variance_penalty` 三档系数。
#
# **退路，不是主路径**（2026-11-22 起）：方差维度已由 `plan` 的二阶矩算出来，
# 评分走 `max(cost_score, tail_score)`（见 `grade.row_of`）。这三档是拍的系数，
# 只在拿不到方差（来源没有 `yield_cv`）时才会用到，用它必须在报告里标 `calibration`。
# 当前生产代码没有调用者，保留是为了「没有二阶矩的旧数据」还有据可依。
VARIANCE_PENALTY: dict[str, float] = {"low": 1.0, "medium": 1.2, "high": 1.5}

# 概率 → 方差档位。按概率从高到低匹配，第一项命中即返回。
PROBABILITY_TO_VARIANCE: tuple[tuple[float, str], ...] = (
    (0.5, "low"),
    (0.1, "medium"),
    (0.0, "high"),
)

# 分数区间上下界。
#
# 以前是 0–20 且**每 1 分翻倍**，实测全库只用到 0–11 档：同是「几秒内」的
# 东西全挤在 0 档（占 36%），0.5 秒和 1.4 秒差 3 倍也分不开。直方图上看不出结构。
# 现在每 1 分 = 成本 ×√2（即「每 2 分翻倍」），同一批数据摊到 0–29 档。
SCORE_MIN = 0
SCORE_MAX = 30

# 分数的零点：`SCORE_FLOOR` 秒记 0 分。
#
# 它**不参与成本计算**，只决定 0 分档覆盖多宽。取 0.7 秒（旧口径 0.1 TU），
# 让「顺手拿」的量级落在 0 分。
SCORE_FLOOR = 0.7
# 每 1 分对应几个倍频程的倒数：2.0 → 每分 ×√2。
SCORE_STEP = 2.0


class UnitError(ValueError):
    """档位名或数值不合法。"""


@dataclass(frozen=True)
class TierScale:
    """以主世界为参考尺的连续细档表。

    主世界划 `overworld_tiers` 档（N）：第 1..N 档的边界是 `reference / 2^(N-1) ... reference`，
    即第 N 档上界是 `reference`；从第 N+1 档起按 ×2 自然向上延伸，不封顶。
    下界 / 末地没有单独锚点，它们的物品按成本直接落进 >N 档。

    SABCD 五级合并已暂停：`band_of_tier` / `band_of` 恒返回 `None`（先不分级）。
    """

    reference: float
    overworld_tiers: int = OVERWORLD_TIER_COUNT

    def __post_init__(self) -> None:
        if (
            not isinstance(self.reference, (int, float))
            or isinstance(self.reference, bool)
            or not math.isfinite(self.reference)
            or self.reference <= 0
        ):
            raise UnitError(f"主世界参考尺必须为正的有限数：{self.reference}")
        if (
            not isinstance(self.overworld_tiers, int)
            or isinstance(self.overworld_tiers, bool)
            or self.overworld_tiers < 1
        ):
            raise UnitError(f"主世界档数必须是正整数：{self.overworld_tiers}")

    @classmethod
    def from_reference(
        cls, reference: float, overworld_tiers: int = OVERWORLD_TIER_COUNT
    ) -> "TierScale":
        return cls(reference=float(reference), overworld_tiers=overworld_tiers)

    @staticmethod
    def _pow2(exponent: int) -> float:
        if exponent > 1023:
            return math.inf
        if exponent < -1074:
            return 0.0
        return 2.0 ** exponent

    def tier_of(self, cost: float) -> int:
        """成本落在第几档（从 1 开始）；超出主世界 N 档后按 ×2 自然延伸。"""
        if (
            not isinstance(cost, (int, float))
            or isinstance(cost, bool)
            or not math.isfinite(cost)
            or cost <= 0
        ):
            raise UnitError(f"代价必须为正：{cost}")
        # 用 frexp 取指数：ratio = m * 2^e，floor(log2) = e - 1，避免 log2 的边界抖动。
        _mantissa, exponent = math.frexp(cost / self.reference)
        tier = max(1, self.overworld_tiers + 1 + (exponent - 1))
        # 与边界的乘法结果对齐，防止浮点误差把恰好落在边界上的成本分错档。
        while tier > 1 and cost < self.bounds_of_tier(tier)[0]:
            tier -= 1
        while self.bounds_of_tier(tier)[1] <= cost:
            tier += 1
        return tier

    def band_of_tier(self, tier: int) -> None:
        """SABCD 分级暂停（先不分级）：仍接受档号做校验，但恒返回 `None`。"""
        self.bounds_of_tier(tier)
        return None

    def band_of(self, cost: float) -> None:
        """SABCD 分级暂停（先不分级）：恒返回 `None`。"""
        self.tier_of(cost)
        return None

    def bounds_of_tier(self, tier: int) -> tuple[float, float]:
        """第 `tier` 档的 `[low, high)` 成本区间；第 1 档下界为 0，高档开放。"""
        if not isinstance(tier, int) or isinstance(tier, bool) or tier < 1:
            raise UnitError(f"档位必须是正整数：{tier}")
        high = self.reference * self._pow2(tier - self.overworld_tiers)
        low = (
            0.0
            if tier == 1
            else self.reference * self._pow2(tier - self.overworld_tiers - 1)
        )
        return low, high


# 主世界参考尺的冻结上界（第 OVERWORLD_TIER_COUNT 档上界，TU）。
# 取 ADR 0030 设计时的下界入口基线值；不再跟随当前入口成本移动——否则入口一降，
# 整把尺子跟着缩，物品档位不降，「降难度」的效果被抵消。
OVERWORLD_TIER_REFERENCE = 156.29


def baseline_tier_scale() -> TierScale:
    """冻结基线细档表（主世界参考尺，不随当前入口成本移动）。"""
    return TierScale.from_reference(
        OVERWORLD_TIER_REFERENCE, OVERWORLD_TIER_COUNT
    )


def free_coverage(name: str) -> float:
    try:
        return FREE_COVERAGE[name]
    except KeyError:
        raise UnitError(
            f"free_coverage 档位 {name!r} 不在三档内：{sorted(FREE_COVERAGE)}"
        ) from None


def variance_penalty(name: str) -> float:
    try:
        return VARIANCE_PENALTY[name]
    except KeyError:
        raise UnitError(
            f"variance_penalty 档位 {name!r} 不在三档内：{sorted(VARIANCE_PENALTY)}"
        ) from None


def variance_tier_for_probability(probability: float) -> str:
    """概率映射到方差档位。映射规则见 ADR 0009。"""
    if not 0.0 <= probability <= 1.0:
        raise UnitError(f"概率必须在 0–1 之间：{probability}")
    for threshold, tier in PROBABILITY_TO_VARIANCE:
        if probability >= threshold:
            return tier
    return PROBABILITY_TO_VARIANCE[-1][1]


def score_from_cost(cost: float) -> int:
    """代价（TU）→ 0–30 诊断分数：每 1 分 = 成本 ×√2。

    零点在 `SCORE_FLOOR`（0.7 秒）：比它更便宜的夹到 0 分。定级用 `TierScale`，
    这个分数只用于快速看成本量级。
    """
    if cost <= 0:
        raise UnitError(f"代价必须为正：{cost}")
    raw = round(math.log2(cost / SCORE_FLOOR) * SCORE_STEP)
    return max(SCORE_MIN, min(SCORE_MAX, raw))


def score_bounds(score: int) -> tuple[float, float]:
    """某个分数档对应的整次成本区间 `[low, high)`。

    `score_from_cost` 的逆运算：柱子、刻度、直方图分档都靠它，避免各写一份。
    """
    low = SCORE_FLOOR * 2 ** ((score - 0.5) / SCORE_STEP)
    high = SCORE_FLOOR * 2 ** ((score + 0.5) / SCORE_STEP)
    return low, high


def score_of_cost(cost: float) -> float:
    """代价（TU）→ **连续**分值（不取整）。图上的标记线用这个定位。"""
    if cost <= 0:
        raise UnitError(f"代价必须为正：{cost}")
    return math.log2(cost / SCORE_FLOOR) * SCORE_STEP
