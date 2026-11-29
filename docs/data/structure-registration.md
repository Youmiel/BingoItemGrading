# 升版本 / 新增结构时的登记清单

统计产物由采集侧与本项目的模板解析自动生成，**但结构集合的映射仍是人工表**。
本文说明哪些会自动到位、哪些必须补、漏了会怎样，以及怎么用 `bg doctor` 找出来。

## 自动到位（不需要动手）

升版本后重跑 `bg data ingest` + `bg data loot`，以下数据会自己出现：

| 数据 | 来源 |
|---|---|
| `structure_density`（集合级间距、样本数、分位数） | 采集侧 `structure-spacing.json` |
| `structure_content`（变体级箱数、方块、实体） | 模板（`template_containers/blocks.jsonl`）优先，实测兜底 |
| `loot_expectation`（表级每箱期望 + 集合级聚合行） | `bg data loot` 解析原版战利品表 |
| `mob_spawn` / `trade_offer` / `ore_density` 等 | 采集侧与配方解析，与结构映射无关 |

## 必须人工补（两处）

### 1. `[loot_prefixes]`：箱子表路径 → 结构集合

**漏了会怎样**：`set_for_table()` 返回 `None` → 动作层记「表未映射到结构集合」→
该表的所有物品少一条箱子来源。若某物品只有这一条来源，它会掉进
`actions.jsonl` 的 `no_action_items`，在 `bg grade` 里根本没有分数。

```toml
[loot_prefixes]
"chests/crystal_grotto/" = "minecraft:crystal_grotta"   # 键不带命名空间
```

匹配是**最长前缀**，`chests/` 这种宽前缀会抢走更具体的条目，加新行时注意顺序无关（按长度取最长）。

### 2. `[structure_members]`：集合 → 变体

**漏了会怎样**：`containers_per_site()` 走 `members_of()` 取不到变体样本 →
「跑一趟」路线缺席（记「缺每处箱数」）→ 该结构的箱子只能退回逐表路线，
行程与开箱时间无法共享，单价偏高。

```toml
[structure_members]
"minecraft:crystal_grotta" = ["minecraft:crystal_grotto_core"]
```

变体名可以从 `structure_density` 行的 `structure_ids` 抄（采集侧按集合测过，
它知道每个集合含哪些变体）。

## 可能要补（三处，漏了不报错但有偏差）

| 表 | 漏了的后果 | 是否静默 |
|---|---|---|
| `[structure_depths]` | 地下结构只算跑图、不算竖井，**偏乐观** | 不静默：写进 `bundle.note`「行程只算了跑图，未含竖井」 |
| `[underground_sets]` | 地下结构按地表系数算跑图（少 2 倍），**偏乐观** | **静默**，只能靠人看数值合不合理 |
| `[structure_maps]` | 「知道位置」被白送，少了找图那一趟 | 不静默：`loot_*` 的 label 里不出现地图前置 |

`[feature_volumes]` 只服务地牢（`monster_rooms`）这类没有包围盒的结构，
新结构一般不需要。

## 操作流程

```powershell
# 1. 同步上游产物，重建统计与来源
grading data sync
grading data ingest --pack <版本>
grading data loot --pack <版本>
grading index sources --pack <版本>

# 2. 看缺口：这一条会把所有需要人工补的映射列出来
grading doctor --pack <版本>

# 3. 按提示补 structure_sets.toml，再跑一遍
grading index actions --pack <版本>
grading grade --all --pack-version <版本> --table-out build/all.csv
```

`bg doctor` 的 `structure-sets` 检查给出**五类差集**，每类都写明该改哪张表：

| 差集 | 含义 | 改哪里 |
|---|---|---|
| `unregistered_sets` | 有集合级密度、但没有 members | `[structure_members]` |
| `unregistered_variants` | 有结构内容、但不属于任何集合 | `[structure_members]` |
| `unmapped_tables` | 箱子表映射不到集合 | `[loot_prefixes]` |
| `stale_members` | 登记的集合在统计里完全没有数据（删除或改名） | 删/改 `[structure_members]` |
| `dangling_prefix_sets` | 前缀值指向未登记的集合（拼错） | `[loot_prefixes]` / `[template_prefixes]` |

## 已知的合法例外

这三类**不该**被当成缺口：

- **`source=feature` 的行**（沙漠水井、地表岩浆湖）：WSGC 对它们恒写
  `setKnown: false`，因为它们不是 `worldgen/structure_set` 定义的结构。
  导入时按 `source` 排除，不写 `set_known`。
- **`minecraft:monster_rooms`**：地牢是 feature，没有集合级密度，
  到达成本按体积占比（`structure_search_cost`）估，不要求 density 行。
- **`minecraft:surface_lava_lake`**：岩浆湖走 `_import_lava` 单独写行，
  没有变体，不要求 members。

## 扩展点：地标（landmark）需要上游一起改

沙漠水井这类「可疑方块聚类成实例」的地标，集合名由 **WSGC 侧的白名单**决定
（`src/analyze/production/landmarks.ts` 的 `LANDMARK_SETS`）。新地标若上游没登记，
`set` 会退化成 `minecraft:<owner>`（单数），与本项目的 TOML 对不上。

处理顺序：先确认上游是否给了正确的集合名，再在本地补映射。
上游产物只提供 `structure` 与 `set` 两个字段，`bg doctor` 能看出
「本地没登记这个集合」，但**看不出**上游是不是给了个错名字——
那需要对照 `structure-interior.*.json` 的 `set` 与官方结构集合定义。
