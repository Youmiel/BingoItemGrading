# ADR 0026：与 RecipeAnalysis 共用战利品表解析层

## 背景

两个项目读同一批原版数据包，语法层的判断完全一致：

| 位置 | modern（26.x） | legacy（≤1.20） |
|---|---|---|
| 函数数组 | `modifier` | `functions` |
| 条件 | 单数 `condition` | 数组 `conditions` |
| 条件内类型键 | `type` | `condition` |
| 序列 | 有 `random_sequence` | 无 |

RecipeAnalysis 的 `adapters/loot.py` 已经把这四件事处理干净（含「未知类型不静默丢弃」），
本项目的 `loot/expect.py` 又写了一版。两版的分叉是迟早的事——一边修了 `unenchanted_chance`，
另一边仍按 `chances` 数组读，同一张表在两边给出不同的掉率。

## 决定

抽出独立包 `datapack_canon`（仓库 `DatapackCanon`），只放**语法还原**：

- `pack.loot`：`normalize_table(doc, table_id)` → `Table`（`Pool` / `Entry` 树，保留 `raw`）、
  `condition_type` / `normalize_conditions` / `normalize_functions` / `walk_entry`、
  `fact_payload(table)` → RecipeAnalysis 的事实形状
- `pack.recipe`：`normalize_recipe` / `ingredient_slots` / `RecipeIR`
- `pack.trade`、`pack.template`、`nbt.snbt`、`util.json`

不放的东西同样重要：

- **语义**（`serializer → station`、legacy 表映射）留在 RecipeAnalysis 的 IR 层。
- **概率与代价**留在 BingoItemGrading 的 `loot/expect.py`：上游按存在性求解，刻意不算数量。

## 接线方式

`DatapackCanon` 是独立仓库（[GitHub](https://github.com/Youmiel/DatapackCanon)），两个项目各自以可编辑方式安装它：

```bash
git clone https://github.com/Youmiel/DatapackCanon.git
pip install -e DatapackCanon
```

- 两边都以 `from datapack_canon.pack.loot import ...` 导入。
- 代码物理只有一份，两个项目不保留副本。
- 子包职责与依赖约束见该仓库的 `README.md`。

## 判据

改动前后必须逐字节一致：

- `tools/check_loot_parity.py`：原版表与地形包覆盖表，比较 `fact_payload` 的 JSON 文本与 `missing` 列表，**0 处差异**。比较时剔除适配器在语法层之上补的 `map_*` / `product_id`。
- 两个项目的全量测试通过；重跑 `ra ingest --label <label>` 后对应事实文件的 SHA-256 不变。

## 后果

- `DatapackCanon` 有独立的版本与发布流程；`SCHEMA_VERSION` 按数据族演进，不再需要人工同步两份代码。
- 新增实例：`tools/check_loot_parity.py` 依赖上游项目 `RecipeAnalysis` 存在；`data/upstream/` 不入库，
  所以它是**本地校验**，不是 CI 守卫。

## 后续（2026-12-03）：从「只放语法」扩到「凡两侧一致的复用件」

最初的措辞是「只放语法还原」。实际维护下来，判断标准不该是「是不是语法」，而是
「两侧是否需要同一份、且不依赖各自的规则模型」。按这个标准又上提了四类：

- `pack.tag`：标签行归一与递归展开。两侧原各有一份，算法一致、输入形态不同
  （jsonl 行 vs `Fact` 对象）。
- `pack.trade.count_range`：`{min, max}` 区间的**识别**。取中点当期望的口径仍留在下游。
- `contracts.facts`：`facts/*.jsonl` 行的最小形状断言（顶层对象 + `payload` 对象 +
  可选键类型）。**不复制 `KINDS` 枚举**——种类表属于生产方。
- `render`：`PathGraph` 容器、DOT 生成、配色常量。项目特化的中文文案与成本档位
  仍留在各项目；样式差异通过 `options` 上的可选属性读取。

判据不变：改动前后两侧全量测试通过；共享实现替换后产物逐字节一致。
