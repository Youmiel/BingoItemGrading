"""可选的全库价格缓存。图仍由 actionsets.read 校验，评分与渲染每次重做。"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from datapack_canon.util import graph as graph_utils

from ..plan import ActionSet, Curve


class Price(NamedTuple):
    cost: float | None
    whole: float | None
    route: str
    label: str
    variance: float
    segments: int


def _fingerprint(value: object) -> str:
    # 对完整的不可变数据取指纹，不能用报告里的 as_dict()（金额有舍入）。
    return hashlib.sha256(repr(value).encode()).hexdigest()


def _policy(count: float) -> str:
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256(repr((sys.version, count)).encode())
    for path in [Path(graph_utils.__file__), *sorted(root.rglob("*.py"))]:
        digest.update(path.name.encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _affected(actionset: ActionSet, old: dict[str, str], new: dict[str, str]) -> set[str]:
    """沿所有候选动作向上游目标传播，含副产物、环和以前没选中的路线。"""
    dirty = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
    users: dict[str, set[str]] = {}
    for action in actionset.actions:
        for req in action.requires:
            users.setdefault(req.item, set()).update(action.yields)
    todo = list(dirty)
    while todo:
        for item in users.get(todo.pop(), ()):
            if item not in dirty:
                dirty.add(item)
                todo.append(item)
    return dirty


@dataclass
class GradeCache:
    """每份动作图只保留最近一次查询。损坏、缺失、策略变化都回退到正常求解。"""

    path: Path
    policy: str
    graph: str
    prices: dict[str, Price] = field(default_factory=dict)
    signatures: dict[str, str] = field(default_factory=dict)
    budget: int = 0
    hit: bool = False

    @classmethod
    def open(
        cls, path: Path, actionset: ActionSet, items: list[str], count: float, *, rebuild: bool
    ) -> GradeCache | None:
        try:
            policy = _policy(count)
        except OSError:
            return None
        cache = cls(path.with_name(path.name + ".grades.json"), policy, _fingerprint(actionset))
        if rebuild:
            return cache
        try:
            data = json.loads(cache.path.read_bytes())
            body = data["body"]
            if data["checksum"] != _fingerprint(body) or body["policy"] != policy:
                return cache
            prices = {name: Price(*values) for name, values in body["prices"].items()}
            signatures = dict(body["signatures"])
            budget = int(body["budget"])
            hit = body["graph"] == cache.graph and prices.keys() == set(items)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return cache
        cache.prices, cache.signatures, cache.budget, cache.hit = prices, signatures, budget, hit
        return cache

    def refresh(self, actionset: ActionSet, curves: dict[str, Curve], budget: int) -> None:
        # 图变动时先重求连续曲线，剪枝、并行组、自举限制等都由求解器处理。
        # 曲线相同也要比较每段的动作，整次取整、前置或方差可能已经变了。
        by_id = {a.action_id: a for a in actionset.actions}
        # 保留排序后的段序。level 是全图拓扑编号，排序后不参与取价；
        # 增删无关物品会移动编号，不应因此让全库失效。
        signatures = {
            name: _fingerprint([
                (s.action_id, s.unit_cost, s.capacity, s.start, s.label,
                 s.members, s.fixed, s.cv, by_id.get(s.action_id))
                for s in curve.segments
            ])
            for name, curve in curves.items()
        }
        if self.prices:
            for name in _affected(actionset, self.signatures, signatures):
                self.prices.pop(name, None)
        self.signatures, self.budget = signatures, budget

    def save(self, items: list[str]) -> None:
        body = {
            "policy": self.policy, "graph": self.graph, "budget": self.budget,
            "signatures": self.signatures,
            "prices": {name: list(self.prices[name]) for name in items},
        }
        data = {"body": body, "checksum": _fingerprint(body)}
        try:
            with TemporaryDirectory(dir=self.path.parent) as directory:
                temp = Path(directory) / "grades.json"
                temp.write_bytes(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())
                temp.replace(self.path)
        except (OSError, ValueError):
            # 缓存仅作加速，目录只读或空间不足时仍可正常输出。
            return
