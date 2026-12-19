"""测试引导：在 `bingo_grading` 被 import 之前准备好 `config.yml`。

上游项目目录没有默认值，缺配置会在第一次访问 `paths.REF_*` 时报错。测试不能
依赖开发者本机的配置，所以这里按顺序取：

1. 已有的 `BG_CONFIG` 环境变量（尊重开发者显式选择）；
2. 仓库根的 `config.yml`（若存在）；
3. 否则在临时目录生成一份占位配置——测试全部用 `tmp_path` 造假目录树，
   不读真实上游产物，因此占位路径不需要存在。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _placeholder() -> Path:
    values = {
        "recipe_analysis": ROOT / "_no_such_upstream_" / "RecipeAnalysis",
        "collector": ROOT / "_no_such_upstream_" / "WorldGenStatsCollector",
    }
    directory = Path(tempfile.mkdtemp(prefix="bg-test-config-"))
    target = directory / "config.yml"
    lines = ["paths:"] + [
        f"  {key}: {value.as_posix()}" for key, value in values.items()
    ]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _bootstrap() -> None:
    if os.environ.get("BG_CONFIG"):
        return
    local = ROOT / "config.yml"
    os.environ["BG_CONFIG"] = str(local if local.exists() else _placeholder())


_bootstrap()


# ---------------------------------------------------------------- 领域分类
#
# `tests/` 按领域分目录，目录名就是领域名；marker 在收集阶段按目录自动打，
# 测试文件本身不写 `pytestmark`。加新文件时放进对应目录即可，漏放会被
# `tests/test_domains.py` 报出来（根目录只允许元测试）。
#
# 用法：`pytest -m solving`、`pytest -m "not infra"`。
TESTS = Path(__file__).resolve().parent

DOMAIN_DIRS: tuple[str, ...] = (
    "contract",   # 登记表、常量与文档契约
    "parsing",    # 上游产物解析与导入
    "sources",    # 来源与动作图构建
    "solving",    # 求解、评分与组合需求
    "render",     # 直方图、路径图等输出渲染
    "infra",      # 路径解析、配置与同步校验
    "invariants", # 全库不变量
)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """收集阶段给用例打 marker。

    1. 领域：按所在目录（`tests/<domain>/`）。
    2. 集成：凡是有 `skipif` 的用例——它们都要求 `data/`、`build/` 或外部工具
       存在，缺了就跳过。这类用例要现场构建动作图，单条 1–30 秒，是日常回归
       的主要耗时来源；默认用 `addopts` 排除，改完核心逻辑时再跑。
    """
    for item in items:
        try:
            relative = Path(str(item.fspath)).resolve().relative_to(TESTS)
        except ValueError:
            continue
        parts = relative.parts
        if len(parts) >= 2 and parts[0] in DOMAIN_DIRS:
            item.add_marker(getattr(pytest.mark, parts[0]))
        if any(marker.name == "skipif" for marker in item.iter_markers()):
            item.add_marker(pytest.mark.integration)



@pytest.fixture(scope="session")
def snapshot_26_3():
    """进程内共享只读快照，修改数据的测试须自行创建 store。"""
    from bingo_grading import paths
    from bingo_grading.stats import store

    return store.load(paths.STATS_ROOT / "26.3")


@pytest.fixture(scope="module")
def ctx(snapshot_26_3):
    """每个测试模块独立持有装配缓存和说明。"""
    from bingo_grading.case.context import CaseContext

    return CaseContext(store=snapshot_26_3)
