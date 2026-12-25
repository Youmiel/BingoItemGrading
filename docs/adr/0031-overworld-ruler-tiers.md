# 0031 主世界参考尺的连续细档（SABCD 暂停）

## 背景

[ADR 0030](0030-dimension-anchored-tiers.md) 让细档边界每次从当前动作图求解
两道维度门的整次成本。实际使用中发现：目标是把**下界 / 末地物品的难度降下来**，
而入口成本下降时档位边界会跟着一起缩（`G_N` 同时决定主世界 8 档与下界段的切点，
`G_E` 决定末地 5 档的起点），物品的档位不降，降难度的效果被抵消。
`build/all_2026-12-25.csv` 也印证了这一点：入口从旧基线 156.29 / 1137.41 降到
119.56 / 639.62 后，原本的 SABCD 合并让下界 49 件落成主世界波段 B、末地 18 件落成
下界波段 A——波段语义与维度错位。

## 决策

档位尺改为**以主世界为参考尺**，上界冻结（`units.OVERWORLD_TIER_REFERENCE = 156.29`，
取 ADR 0030 设计时的入口基线，不跟当前入口成本走）：

- 主世界划 `N = OVERWORLD_TIER_COUNT = 8` 档：第 1..N 档边界为 `R / 2^(N-1) ... R`
  （每档 ×2），第 1 档下界为 0，第 N 档上界为 `R`；
- 第 N 档之后按同一倍率 ×2 **自然延伸到无穷**：第 N+1 档 `[R, 2R)`、
  第 N+2 档 `[2R, 4R)`……；
- 下界 / 末地**没有单独锚点**，它们的物品按整次成本直接落进同一阶梯（高于 R 的自然进入 >N 档）；
- **SABCD 五级合并暂停**：`TierScale.band_of` / `band_of_tier` 恒返回 `None`，
  表的 `band` 列先留空（先不分级）；
- `units.baseline_tier_scale()` 用 `TierScale.from_reference(R, N)`；
  `tiering.scale_from_curves()` / `scale_for_graph()` 返回该基线（保留签名）。

当前入口成本仍可查询：`tiering.gate_costs_from_curves()` 照旧返回求解值，
直方图用它画**粗彩色虚线**（当前下界/末地门槛），与细档虚线（主世界参考尺）分开显示。
直方图可用 `bg grade --histogram-tier-reference R --histogram-tier-count N` 临时换尺。
需要重新标定时手动改 `units.OVERWORLD_TIER_REFERENCE` / `units.OVERWORLD_TIER_COUNT`。

## 后果

- 模型修正（如下界/末地成本下降）后物品档位会真实下降；入口变化不再自动重排全库档位。
- 当前 26.3 库（reference 156.29 / N 8）：主世界 1377 件分布在 1–16 档；
  下界 112 件落在 8–13 档；末地 36 件落在 11–12 档（门槛 639.62 在 11 档内）。
- `band` 列暂为空；将来重新设计五级合并时只需基于 `tier` 加一层映射，档位与成本不用重算。

