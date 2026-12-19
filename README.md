# BingoItemGrading

Minecraft Bingo 地形包物品固有难度评分。给定一个地形包的可达性产物与一批世界统计，算出每件物品的 0–30 固有难度分，并保留「哪条路径、哪个维度、哪行统计」的追溯链。

分数描述的是物品在地形包下的固有难度，与 Bingo 卡无关；卡是下游产物。

## 相关项目

- `BingoItemGrading`：本仓库。基于 RecipeAnalysis 的可达性图与 WorldGenStatsCollector 的世界统计，把获取方式展开成动作图，给每个动作配时间代价（TU），求解整次成本，输出每件物品的 0–30 固有难度分。
- `RecipeAnalysis`：解析指定版本的服务端 jar 与反编译源码，判定每件物品能否获取、经由什么。用 datagen 与编译取值主类拿到运行时常量，再在原版数据包上做可达性搜索，输出 `reachability.jsonl`，不可达的给可复算归因。
- `WorldGenStatsCollector`：采集真实世界的生成统计，包括矿石与方块密度、群系斑块、结构间距、岩浆湖。自动装配 Fabric 服务端，用 Chunky 预生成区块后直接读 region 文件统计，不靠理论推算。
- `DatapackCanon`：RA 与 BIG 共用的语法层。把原版与地形包 overlay 两套数据包方言归一成同一种解析结果，并提供上游产物的路径契约。纯 Python 包，两边各以可编辑方式安装，代码只有一份。
- `TimingMeasurements`：测量玩家实际做一件事要多久，给出 `gamedata.py` 里的秒数与倍率。模组按 tick 记录事件，数据包提供标准场景并自动判定终点，真人实跑 n≥30，用 bootstrap 出均值与置信区间。

必要程度分三档：

- 运行时依赖：`DatapackCanon` 不装，RecipeAnalysis 与 WorldGenStatsCollector 都跑不起来。
- 同步时依赖：RecipeAnalysis 与 WGSC 只在 `bg data sync` / `bg data ingest` 时被读取，日常运行读 `data/` 自持的快照。
- 追溯时依赖：TimingMeasurements 只在查某个秒数的依据时需要，不参与任何日常命令。

## 当前范围

已实现：

- 世界统计层：分层 schema、快照读写、查询回退链、缓存与失效索引。
- 统计导入：读采集侧 `schemaVersion: 2` 产物（三维度群系级矿石/方块密度、纵段剖面、群系斑块、结构间距、实体、岩浆湖）转成统计行，写 `target.json` 溯源，并输出缺口报告。
- 战利品期望：自己解析战利品表（原版 + 地形包覆盖）算单箱期望，落成 `loot_expectation`。上游只管存在性，期望归本项目（ADR 0017）。
- 上游接入：把可达性图产物导出来源路径索引，带硬前置、概率、来源类别与行动路线。
- 槽位候选：来源索引 + 配方链展开，生成「物品 × 路线 × 获取方式」候选，并给出覆盖率报告。
- 难度表与直方图：任意物品从来源索引自动拼动作图，求解出主路线、备选段与整次成本，输出整次成本（TU）与直方图；直方图横轴是整次成本的对数箱，每箱一根柱、三个维度堆叠。
- 路线合成图：`bg plan --graph-out` 把前几条路线画成 DOT/SVG/HTML；图是 RecipeAnalysis 那套 item / rule 二分结构（矩形=物品、菱形=动作），渲染层直接复用它的 `PathGraph` + `build_dot`。target 的候选来源里成本最低的那条标红，其余按与最优路线的成本比由浓到浅。**成本与调用次数按整次调用口径**（与 `bg grade` 同一份递归）：不可分割的动作写「整次调用 = 52.22 TU」（多趟写「整次调用 ×12」），不会出现「调用 0.54 次」。

两个上游项目的**源码目录位置可配**（见下文「外部数据」），产物由 `bg data sync` 复制进 `data/`。`data/stats/<pack_version>/` 是采集侧一次运行的加工结果（含 `target.json`：种子、地形包哈希、jar 哈希），`26.3` 只是当前目录名。

`data/stats/<pack_version>/` 存成三个文件：`meta.json`（布局版本、去重后的 `note` / `derived_from` / `provenance`）、`spatial.jsonl.gz`（可回退的空间测量，读取兼容旧的 `spatial.jsonl`）、`facts.jsonl`（按名字精确连接的命名事实）。结构、矿石、斑块、方块密度与战利品期望均已覆盖；敲对生物密度无法从静态存档测得，改由刷怪规则事实推出。

## 环境

```bash
python -m venv .venv
.venv\Scripts\activate            # 非 Windows：source .venv/bin/activate

# 数据包语法层，两个分析项目共用
git clone https://github.com/Youmiel/DatapackCanon.git
pip install -e DatapackCanon
pip install -e ".[dev]"
```

装好后有两个等价入口：`grading`（全名）与 `bg`（短别名），下文一律写 `bg`。Python 包名是 `bingo_grading`。

### 测试

测试分两层。改功能时的反馈回路只跑快速层（不读 `data/`、`build/`）：

```bash
pytest                        # 快速层
pytest -m integration -n 8    # 集成层
pytest -o addopts=""          # 两层全跑
pytest -o addopts="" -n 8 --dist=loadscope  # 每个进程复用一份快照
pytest -m solving             # 按领域筛选（可与上面组合）
```

`integration` 是自动标记：凡是带 `skipif` 的用例都依赖真实数据或外部工具，
需要现场构建动作图，单条 1–30 秒。`slow` 的用例也在其中。日常改核心逻辑
（求解器、供给曲线、评分）时先跑快速层，改到数据通路再跑完整层。

领域按目录划分，marker 由 `tests/conftest.py` 按目录名自动打：
`contract`（登记表与常量）、`parsing`（上游产物解析）、`sources`（来源与动作图）、
`solving`（求解与评分）、`render`（直方图与路径图）、`infra`（路径与配置）、
`invariants`（全库不变量）。新测试放进对应目录即可，`tests/test_domains.py`
会检查根目录没有游离文件、领域目录不为空。

需要 Python 3.11+。

### 外部数据

所有外部数据的路径由 `src/bingo_grading/paths.py` 唯一解析，优先级是 **显式参数 > `data/` 自持**（ADR 0025）。
运行态**不回退到上游项目**：`ref/` 是不入库的本地检出、没有可迁移性，缺 `data/` 就是缺数据，
由命令报缺口，而不是悄悄去读开发者本机的别的目录。`config.yml` 里的两个上游目录只被
`bg data sync` / `bg data verify` 使用。

**本仓库自己的目录不可配**，它们是 `src/bingo_grading/paths.py` 常量区里的固定值（`data/` 及其子树、`build/`）。
配置里只有两项——两个上游项目的源码目录（只用于同步）：

```bash
cp config.example.yml config.yml    # config.yml 不入库
```

```yaml
paths:
  recipe_analysis: '../RecipeAnalysis'          # RecipeAnalysis 仓库根
  collector: '../WorldGenStatsCollector'        # WGS 仓库根
```

两项都必填、没有默认值；缺文件、缺项、空值、未知项都会在读配置时报错退出。
相对路径按配置文件所在目录解析。查找顺序是环境变量 `BG_CONFIG` → 当前工作目录 → 仓库根。
`~` 会展开。

值是**标准 YAML**（PyYAML 解析），注释、引号、多行都按规范来。唯一一处定制：
所有标量都按字符串读，不做隐式类型推断——否则 `26.3` 会变 float、`on` 会变 bool。
路径一律用**单引号**包起来：YAML 的单引号不做转义，Windows 路径里的反斜杠可以
原样写；双引号会把 `\g`、`\R` 当非法转义而报错。

```bash
bg config --pack 26.3            # 上游两项目录 + 本仓库固定目录的生效路径与是否存在
```

`data/` 下**只有 `knowledge/` 入库**。
`upstream/` 是 `bg data sync` 从两个上游项目复制出来的副本，入库等于自己
维护一份副本，上游更新后两边就分叉了；
`stats/` 是 `bg data ingest` 与 `bg data loot` 从 `upstream/` 加工出来的快照，
同样可重建。
`knowledge/` 是人工维护的分类映射，上游没有对应物，必须入库。

| 类别 | 位置 | 源 | 入库 |
|---|---|---|---|
| 合并后的数据包 | `data/upstream/<pack>/datapack/` | `RecipeAnalysis/inputs/<pack>/datapack-merged/data/`（原版 ⊗ 地形包 overlay 的生效结果，整个约 78 MB） | 否 |
| 上游产物 | `data/upstream/<pack>/` | `RecipeAnalysis/output/<pack>/` 与采集侧 `stats/<run>/` | 否 |

**地形包是原版地形的增量补丁**，只覆盖它关心的少数文件（当前包只有 2 张战利品表），其余一律沿用原版。包内还按 `pack.mcmeta` 声明的数据包格式区间分层（overlay），哪一层生效由原版 `version.json` 的 `pack_version.data_major/minor` 决定，**不是目录名**。

**overlay 判定与逐层覆盖由 RecipeAnalysis 完成**，产物是 `inputs/<pack>/datapack-merged/`；本项目**整包同步**它的 `data/`（不挑文件、不按类型过滤），用的时候从里面取 `minecraft/loot_table`。不保留地形包原件，也不重复实现合并语义。详见 ADR 0029。

**战利品表的解析与 RecipeAnalysis 共用**独立的 `datapack_canon` 包（语法归一：两种方言、条件/函数、条目树）。
两个项目各自以可编辑方式安装它，代码物理只有一份。语义与概率不共用：上游按存在性求解，本侧才计算数量。详见 ADR 0026、ADR 0027。

配方的类型化表示（`RecipeIR`）同样来自 `datapack_canon`，本仓库不再保留同构副本。

克隆后按顺序重建 `data/`（约 21 MB，需要 `config.yml` 指的两个上游项目在场）：

```bash
bg data sync --pack 26.3 --dry-run     # 先看要复制什么
bg data sync --pack 26.3               # 复制并写 manifest
bg data verify --pack 26.3             # 校验内容摘要
bg data ingest --pack 26.3             # 采集侧运行目录 → data/stats/<pack>/（meta + spatial + facts）
bg data loot --pack-version 26.3       # 战利品期望 → loot_expectation，并入 facts.jsonl
```

`bg doctor` 的 `data-sources` 检查报告当前解析命中了哪一层：全部 `local` 才算真正摆脱对上游目录的运行时依赖。

## 命令

所有命令都要显式给地形包版本（`--pack-version` / `--pack` / `--label`）；下面的 `26.3` 只是示例，换成你的包版本。逐命令参数、常见任务对照与产物位置见 [docs/command-cheatsheet.md](docs/command-cheatsheet.md)。

```bash
bg doctor --pack 26.3                      # 检查上游产物、统计快照与知识表
bg index actions --pack-version 26.3       # 全库动作图 → build/<pack>/actions.jsonl
bg grade --all --table-out build/all.md --pack-version 26.3
bg grade --all --histogram-out build/histogram.html --pack-version 26.3
bg plan --item minecraft:diamond --graph-out build/graph-diamond --graph-paths 4 --graph-depth 3 --pack-version 26.3
bg observe --item minecraft:iron_pickaxe --table --pack-version 26.3
```

产物默认写到仓库根的 `build/`，可用 `--out` 覆盖。命令不依赖当前工作目录。

### 重复查询和路线展开

- `bg plan --pack-version 26.3 --item minecraft:iron_pickaxe --actions build/26.3/actions.jsonl` 从已建好的全库动作图取依赖子图。先用 `bg index actions` 建图。图里没有逐件建图时的来源诊断，需要这些信息时去掉 `--actions`。维度使用建图时的设置。
- `plan`、`grade` 和 `index actions` 在需要读取统计快照建图时可加 `--stats-index`。首次创建 `build/<pack>/stats.bgidx` 有额外开销，后续按需解码，原始快照变动后自动更新索引。若只替换了压缩空间数据，也要手动重建全库动作图。
- `bg grade --all --pack-version 26.3 --cache-grades` 可复用整次价格。加 `--rebuild` 同时刷新动作图和价格。
- 画合成图时，`--graph-paths` 限制目标路线数，`--graph-branches` 限制每个上游物品的来源数（含最优来源）。`--graph-branch-ratio` 按该物品当前需求的整次成本与局部最优比价。分支数和倍数设为 0 可分别取消限制。要保留被支配的动作，另加 `--no-prune`。

## 数据流

```mermaid
flowchart LR
    RA["RecipeAnalysis<br/>graph.json · facts"] -->|"data sync"| uroot["data/upstream/#lt;pack#gt;/"]
    WGS["WorldGenStatsCollector<br/>一次统计运行"] -->|"data sync"| uroot
    uroot -->|"index sources"| srcidx["source_index.jsonl"]
    uroot -->|"index slots"| slots["slots.jsonl"]
    srcidx -->|"index slots"| slots
    srcidx -->|"index actions"| actions["actions.jsonl"]
    uroot -->|"data ingest"| snap["data/stats/#lt;pack#gt;/<br/>spatial.jsonl.gz · facts.jsonl"]
    snap -->|"stat"| value["值 + 命中的行 + 回退层数"]
    knowledge["data/knowledge/*.toml"] -->|"plan"| costagg["代价聚合<br/>TU / 亮度 / 等级"]
    snap -->|"plan"| costagg
    actions -->|"grade"| gradetable["难度表<br/>TU / 分数 / 可信度"]
    actions -->|"plan"| costagg
    TM["TimingMeasurements"] -->|"实测回填"| gamedata["gamedata.py<br/>秒数与倍率"]
    gamedata -->|"成本系数"| actions
    strategies["strategies/"] -.->|"未实现"| pathnode["path_node / edge"]
```

`data/upstream/` 是所有上游产物的落地点：`bg data sync` 把 RecipeAnalysis 的 `graph.json`、配方规则与 WorldGenStatsCollector 的一次统计运行复制进来，之后各阶段只读这份副本，不再访问上游源码目录。

## 目录

| 路径 | 内容 |
|---|---|
| `data/` | **输入**：上游同步的原始数据、统计快照、手工表 |
| `data/upstream/` | 由 `bg data sync` 从两个上游项目复制，不入库 |
| `data/stats/<pack_version>/` | 统计快照：由 `bg data ingest` 重建，不入库 |
| `data/knowledge/` | 手工知识表：路线集合、战利品表→结构集合映射（入库） |
| `build/` | **输出**：来源索引、动作图、槽位与各类报告，不入库 |
| `src/bingo_grading/paths.py` | 外部路径的唯一解析入口：项目自有目录是常量，上游目录读 `config.yml` |
| `src/bingo_grading/upstream.py` | 上游产物同步与 manifest 校验 |
| `src/bingo_grading/case/` | 取数算子与动作工厂，入口 `registry.builder_for()` |
| `src/bingo_grading/stats/` | 统计模型、快照读写、查询解析、失效索引、外部产物导入 |
| `src/bingo_grading/sources/` | 上游产物读取、来源类别判定、前置闭包、路线判定 |
| `src/bingo_grading/recipes/` | 配方链展开到非合成来源 |
| `src/bingo_grading/loot/` | 战利品表分层加载与期望计算（语法层在 `datapack_canon` 包） |
| `src/bingo_grading/slots/` | 槽位聚合与覆盖率报告 |
| `docs/` | 契约、数据口径、模型与架构文档，分类见 `docs/README.md` |
| `tools/` | 一次性脚本，不作运行入口 |
| `tests/` | 分组测试，不依赖上游项目（`conftest.py` 自动生成临时配置） |
## 文档

分类索引见 [`docs/README.md`](docs/README.md)。最常查的几份：

- 需要上游改什么：[`docs/contracts/upstream-changes.md`](docs/contracts/upstream-changes.md)
- 代码结构与数据流：[`docs/architecture.md`](docs/architecture.md)
- 框架边界（哪些数来自数据、哪些不建模）：[`docs/model/framework-boundary.md`](docs/model/framework-boundary.md)
- 未补的缺口：[`docs/model/gap-register.md`](docs/model/gap-register.md)
- 设计决策：[`docs/adr/`](docs/adr/)