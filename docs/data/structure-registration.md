# 升版本 / 新增结构时的登记清单

三张结构映射表（集合 → 变体、箱子表 → 集合、模板目录 → 集合）**由
`bg data ingest` 从上游产物派生**，落在 `data/stats/<pack>/structure_sets.json`。
`data/knowledge/structure_sets.toml` 只保留上游没有给出的部分。

## 派生用的输入

| 输出 | 上游来源 |
|---|---|
| 集合 → 变体（含 spacing / separation / salt） | 采集侧 `structure-sets.json` 的 `sets[].structures` |
| 模板目录 → 集合 | `worldgen.jsonl` 的 structure → `start_pool` → 递归 `template_pool`；再叠加变体名前缀匹配 |
| 箱子表 → 集合 | `template.jsonl` 的「模板 → loot_tables」＋ `structure_content` 的「变体 → loot_tables」，两边取并集 |

采集侧 2026-11-29 起才输出 `structure-sets.json`；旧版快照没有它，
`bg data ingest` 会在报告的 `structure_registry.error` 里说明。

## 必须人工补的（只有四类）

| TOML 表 | 为什么派生不出来 |
|---|---|
| `[template_prefix_aliases]` | 模板目录名与变体名对不上，且没有 `start_pool` 可追（`fossil/` → `nether_fossil`、`underwater_ruin/` → `ocean_ruin_*`、`woodland_mansion/` → `mansion`） |
| `[feature_members]` | 集合没有 `worldgen/structure_set` 定义（沙漠水井、地牢），不在 `structure-sets.json` 里 |
| `[loot_aliases]` | 上游没记录归属的箱子表：采集侧没扫到容器（海底神殿、女巫小屋）、表属于刷怪笼/发射器（试炼密室）、或同一张表被多个结构借用（`chests/simple_dungeon`） |
| `[feature_volumes]` / `[structure_depths]` / `[structure_maps]` | 版本常量与语义知识（每处占地、结构顶层 y、哪张图指向哪个结构），任何数据源都给不出 |

## 派生结果与 TOML 冲突时

`StructureMaps` 会直接抛 `KnowledgeError`，而不是取其中一边。处理方式：
删掉 TOML 里重复登记的那条（别名只用于「派生不出来」的情形）。

## 操作流程

```powershell
# 1. 同步上游产物，重建统计（顺带派生结构登记）
grading data sync --pack <版本>
grading data ingest --pack <版本>
grading data loot --pack-version <版本>
grading index sources --label <版本>

# 2. 看缺口：派生没能覆盖的部分会列出来
grading doctor --pack <版本>

# 3. 按提示补 `[template_prefix_aliases]` / `[loot_aliases]`，再重跑 ingest
grading data ingest --pack <版本>
grading data loot --pack-version <版本>
grading index sources --label <版本>
grading index actions --pack-version <版本>
grading grade --all --pack-version <版本> --table-out build/all.csv
```

`bg doctor` 的 `structure-sets` 检查给出**五类差集**：

| 差集 | 含义 | 处理 |
|---|---|---|
| `unregistered_sets` | 有集合级密度、但派生没有变体清单 | 重跑 `bg data ingest` |
| `unregistered_variants` | 有结构内容、但不属于任何集合 | 重跑 ingest；feature 结构补 `[feature_members]` |
| `unmapped_tables` | 箱子表映射不到集合 | 重跑 ingest；仍缺则补 `[loot_aliases]` |
| `stale_members` | 集合有变体却无密度行 | 上游删除或改名；确认后无需处理 |
| `dangling_prefix_sets` | 别名值指向未登记的集合（拼错） | 改 `[template_prefix_aliases]` / `[loot_aliases]` |

派生文件里还记录了 `ambiguous_tables`（一张表归属多个集合，需人工裁决）
与 `unresolved_template_segments`（首段既不匹配变体名也没有别名）。

## 已知的合法例外

这三类**不该**被当成缺口：

- **`source=feature` 的行**（沙漠水井、地表岩浆湖）：WSGC 对它们恒写
  `setKnown: false`，因为它们不是 `worldgen/structure_set` 定义的结构。
  导入时按 `source` 排除，不写 `set_known`。
- **`minecraft:monster_rooms`**：地牢是 feature，没有集合级密度，
  到达成本按体积占比（`structure_search_cost`）估，不要求 density 行。
  它同时被排除在 loot 派生的归属候选之外——世界扫描会把别的结构的箱子
  也算到「地牢房间」头上。
- **`minecraft:surface_lava_lake`**：岩浆湖走 `_import_lava` 单独写行，
  没有变体，不要求 members。

## 扩展点：地标（landmark）需要上游一起改

沙漠水井这类「可疑方块聚类成实例」的地标，集合名由 **WSGC 侧的白名单**决定
（`src/analyze/production/landmarks.ts` 的 `LANDMARK_SETS`）。新地标若上游没登记，
`set` 会退化成 `minecraft:<owner>`（单数），与本项目的派生结果对不上。
