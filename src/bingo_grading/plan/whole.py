"""整次调用口径：不可分割的动作至少做一次。

`plan/supply.py` 的曲线是**连续松弛**（可以调用 0.3 次），那是为批量规划设计的。
但「跑一趟结构」要么进要么不进：拿 0.54 趟去比价，会把沉船算得比杀铁傀儡还便宜。

这里实现同一件事的离散口径：`ACTION_KINDS` 里标了 `discrete` 的动作按
`max(1, ceil(需求 / 每次产出))` 计次，其余动作保持线性，并对前置**递归**取整。
`grade`（评分）与 `plan`（路线）共用这一份递归——同一件事只能有一个答案。

    calls = ceil(demand / 一次调用产出)            # 不可分割的动作至少 1 次
    total = 动作自带固定成本 + 动作自身时间 × calls
          + Σ once 前置的整次成本                   # 只付一次
          + Σ per_use 前置的整次成本(qty × calls)   # 跟着调用次数走

`WholeChoice.children` 在 `want_children=True` 时给出完整决策树，路线图用它按整次口径
直接画；全库评分共用搜索结果，去重后只返回根节点。
"""

from __future__ import annotations

import heapq
import math
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import cached_property

from .actions import MODE_PER_USE, Action, ActionSet, Requirement, is_discrete
from .supply import Curve, Segment


@dataclass(frozen=True)
class WholeChoice:
    """某个物品在整次口径下的一次取舍。"""

    item: str
    need: float
    cost: float | None
    action_id: str = ""
    label: str = ""
    variance: float = 0.0
    # 这个动作要被完整执行几次（不可分割动作至少 1，其余等于 `need / 每次产出`）。
    calls: float = 0.0
    # 本动作**自身**那部分成本：`overhead + action.cost × calls`。
    # 与 `children` 的 `cost` 相加正好等于 `cost`——图上的算式靠它才能核对。
    own_cost: float = 0.0
    # 本动作自身那部分的方差（不含前置），去重后重算总数要用。
    own_variance: float = 0.0
    # 这个前置是 `once` 模式（工具、站点、状态）。`once` 在整条路线里只该收一次，
    # `dedupe_once_costs()` 靠这个标记做去重。
    once: bool = False
    # 前置的整次方案（`want_children=True` 时才有内容）。
    children: tuple["WholeChoice", ...] = ()
    source: str = ""
    # 这个节点是否来自完整决策树（含没有前置的叶子）。
    tree: bool = False
    # 不可行的原因：`cycle` = 依赖回到本链路（这条来源不成立），
    # `missing` = 前置缺来源。两者都返回 `cost=None`，图上的「还有 N 条」
    # 需要靠它区分是「依赖自己」还是「贵/缺数据」。
    blocked: str = ""
    # 这条前置在本链路的上游已经付过（同一个 `once` 只收一次），成本记 0。
    already_paid: bool = False
    # 调用方自带的标注，**不参与定价**：`grade.best_bundle()` 用它记
    # `(action_id, 调用次数, 覆盖的目标)`，把「一次买齐」的树投影回 `BundleStep`。
    # `dedupe_once_costs` 走 `dataclasses.replace`，会原样保留。
    payload: object = None

    @cached_property
    def _as_once(self) -> WholeChoice:
        """同一棵子树可能是多个候选的一次性前置，仅标记一次。"""
        return replace(self, once=True)

    @property
    def feasible(self) -> bool:
        return self.cost is not None


_State = tuple[str, float]
_EPS = 1e-9
_MAX_BOUND_UPDATES = 64
_MEMO_KEY = object()


@dataclass(frozen=True, slots=True)
class _Source:
    segment: Segment
    action: Action | None
    effective: float = 1.0
    discrete: bool = False
    overhead: float = 0.0
    requires: tuple[Requirement, ...] = ()

    def offer(self, state: _State, cap: float) -> _Offer | None:
        item, need = state
        if self.action is None:
            # 并行段没有单一动作，保留线性计价与本段的方差。
            seg = self.segment
            return _Offer(
                self, need, seg.fixed_cost + need * seg.unit_cost,
                need * (seg.unit_cost * seg.cv) ** 2, (),
            )
        calls = need / self.effective
        if not math.isfinite(calls):
            return None
        if self.discrete:
            calls = float(max(1, math.ceil(calls - _EPS)))
        own = self.overhead + self.action.cost * calls
        if own > cap or not math.isfinite(own):
            return None
        cv = self.action.yield_cv if item == self.action.item else 0.0
        return _Offer(
            self, calls, own,
            need * (self.action.cost * cv / self.effective) ** 2,
            tuple(
                ((req.item, req.qty * calls), False) if req.mode == MODE_PER_USE
                else ((req.item, req.qty), True)
                for req in self.requires
            ),
        )


@dataclass(frozen=True, slots=True)
class _Offer:
    """一条来源在给定需求下的自付成本及其所有前置。"""

    source: _Source
    calls: float
    own: float
    variance: float
    inputs: tuple[tuple[_State, bool], ...]

    def tree(
        self, state: _State, child_of: Callable[[_State], WholeChoice]
    ) -> WholeChoice:
        # 缓存中的根没有 once 标记。消耗品可直接共享不可变子树。
        children = tuple(
            child_of(key)._as_once if once else child_of(key)
            for key, once in self.inputs
        )
        return WholeChoice(
            item=state[0], need=state[1],
            cost=self.own + sum(c.cost for c in children),
            variance=self.variance + sum(c.variance for c in children),
            action_id=self.source.segment.action_id, label=self.source.segment.label,
            source=self.source.action.source if self.source.action else "",
            calls=self.calls, own_cost=self.own, own_variance=self.variance,
            children=children, tree=True,
        )


@dataclass(frozen=True, slots=True)
class _Price:
    cost: float
    depth: int
    offer: _Offer
    child_bans: tuple[frozenset[str], ...] = ()


_EMPTY_BAN: frozenset[str] = frozenset()
_GAIN_EPS = 1e-12


class _Search:
    """一份动作图、一组曲线、一个外部禁用集合下的整次求解器。"""

    def __init__(
        self, actionset: ActionSet, curves: dict[str, Curve],
        actions_by_id: dict[str, Action] | None, seen: frozenset[str],
    ) -> None:
        self.actionset = actionset
        self.index = actions_by_id
        self.curves = curves
        self.by_id = actions_by_id if actions_by_id is not None else {
            a.action_id: a for a in actionset.actions
        }
        self.seen = seen
        self.sources: dict[str, tuple[_Source, ...]] = {}
        self.base: dict[str, float] = {}
        self.unit: dict[str, float] = {}
        self.upper: dict[str, tuple[float, float]] = {}
        self.flat: dict[str, float] = {}
        self.div_amp_scc: dict[str, int] = {}
        self.zero_expand_scc: dict[str, int] = {}
        self._next_scc = 0
        self.exact: dict[_State, _Price] = {}
        self.scoped_exact: dict[tuple[_State, frozenset[str]], _Price] = {}
        self.trees: dict[_State, WholeChoice] = {}
        self.scoped_trees: dict[tuple[_State, frozenset[str]], WholeChoice] = {}
        self.refined: dict[_State, WholeChoice] = {}
        self.options: dict[_State, tuple[float, tuple[WholeChoice, ...]]] = {}

    def _sources(self, name: str) -> tuple[_Source, ...]:
        curve = self.curves.get(name)
        if name in self.seen or not curve:
            return ()
        result = []
        for seg in curve.segments:
            if seg.members:
                result.append(_Source(seg, None))
                continue
            action = self.by_id.get(seg.action_id)
            if action is None or (effective := action.effective_yield(name)) <= 0:
                continue
            # 去重保留同名 once 的首次付费。先消耗品、后一次性前置，同类按名称，
            # 使首次付费的位置不受输入文件中 requires 的排列影响。
            requires = sorted(action.requires, key=lambda r: (r.mode != MODE_PER_USE, r.item))
            result.append(_Source(
                seg, action, effective, is_discrete(seg.action_id),
                sum(amount for _, amount in action.overhead), tuple(requires),
            ))
        return tuple(sorted(result, key=lambda src: src.segment.action_id))

    def _mark_divisible_amplifying_sccs(self, items: set[str]) -> None:
        """检测会引发无限展开或非法极限的 per_use 环分量。

        1. 纯可分割 per_use 子图：增益环（Π qty/effective < 1，等价于对数图负环）
           或任意零成本环（防止浮点舍入漂移或零成本膨胀）。
        2. 全部零成本 per_use 子图（含离散边）：膨胀环（Π qty/effective > 1），
           防止需求沿零成本混合/离散环倍增至 inf。
        """
        div_adj: dict[str, list[tuple[str, float, bool]]] = {name: [] for name in items}
        zero_adj: dict[str, list[tuple[str, float]]] = {name: [] for name in items}
        for name in items:
            for src in self.sources[name]:
                if src.action is None:
                    continue
                zero_cost = src.overhead == 0.0 and src.action.cost == 0.0
                for req in src.requires:
                    if req.mode != MODE_PER_USE or req.item not in items or req.qty <= 0:
                        continue
                    log_ratio = math.log(req.qty / src.effective)
                    if not src.discrete:
                        div_adj[name].append((req.item, log_ratio, zero_cost))
                    if zero_cost:
                        zero_adj[name].append((req.item, -log_ratio))

        def tarjan(graph: dict[str, list]) -> list[list[str]]:
            index_of: dict[str, int] = {}
            lowlink: dict[str, int] = {}
            on_stack: set[str] = set()
            tarjan_stack: list[str] = []
            comps: list[list[str]] = []
            next_index = 0
            for start in items:
                if start in index_of:
                    continue
                call_stack: list[tuple[str, int]] = [(start, 0)]
                index_of[start] = lowlink[start] = next_index
                next_index += 1
                tarjan_stack.append(start)
                on_stack.add(start)
                while call_stack:
                    u, pos = call_stack[-1]
                    neighbors = graph[u]
                    if pos < len(neighbors):
                        call_stack[-1] = (u, pos + 1)
                        v = neighbors[pos][0]
                        if v not in index_of:
                            index_of[v] = lowlink[v] = next_index
                            next_index += 1
                            tarjan_stack.append(v)
                            on_stack.add(v)
                            call_stack.append((v, 0))
                        elif v in on_stack:
                            if index_of[v] < lowlink[u]:
                                lowlink[u] = index_of[v]
                    else:
                        call_stack.pop()
                        if call_stack:
                            parent = call_stack[-1][0]
                            if lowlink[u] < lowlink[parent]:
                                lowlink[parent] = lowlink[u]
                        if lowlink[u] == index_of[u]:
                            comp: list[str] = []
                            while True:
                                w = tarjan_stack.pop()
                                on_stack.remove(w)
                                comp.append(w)
                                if w == u:
                                    break
                            comps.append(comp)
            return comps

        def has_negative_cycle(nodes: list[str], edges: list[tuple[str, str, float]]) -> bool:
            if not edges:
                return False
            dist = dict.fromkeys(nodes, 0.0)
            limit = len(nodes)
            for step in range(limit):
                changed = False
                for u, v, w in edges:
                    cand = dist[u] + w
                    if cand < dist[v] - _GAIN_EPS:
                        if step == limit - 1:
                            return True
                        dist[v] = cand
                        changed = True
                if not changed:
                    return False
            return False

        def has_any_cycle(nodes: list[str], edges: list[tuple[str, str]]) -> bool:
            if not edges:
                return False
            indeg = dict.fromkeys(nodes, 0)
            out: dict[str, list[str]] = {u: [] for u in nodes}
            for u, v in edges:
                if u == v:
                    return True
                out[u].append(v)
                indeg[v] += 1
            q = deque(u for u, d in indeg.items() if d == 0)
            visited = 0
            while q:
                u = q.popleft()
                visited += 1
                for v in out[u]:
                    indeg[v] -= 1
                    if indeg[v] == 0:
                        q.append(v)
            return visited < len(nodes)

        for comp in tarjan(div_adj):
            comp_set = set(comp)
            edges = [
                (u, v, w, z) for u in comp for v, w, z in div_adj[u] if v in comp_set
            ]
            if not edges:
                continue
            amp = has_negative_cycle(comp, [(u, v, w) for u, v, w, _ in edges])
            zero_cycle = (
                not amp
                and has_any_cycle(comp, [(u, v) for u, v, _, z in edges if z])
            )
            if amp or zero_cycle:
                scc_id = self._next_scc
                self._next_scc += 1
                for u in comp:
                    self.div_amp_scc[u] = scc_id

        for comp in tarjan(zero_adj):
            comp_set = set(comp)
            z_edges = [
                (u, v, nw) for u in comp for v, nw in zero_adj[u] if v in comp_set
            ]
            if z_edges and has_negative_cycle(comp, z_edges):
                scc_id = self._next_scc
                self._next_scc += 1
                for u in comp:
                    self.zero_expand_scc[u] = scc_id

    def prepare(self, item: str) -> dict[str, set[str]]:
        """增量计算可达物品的单价下界、固定下界和一条可行路线的成本上界。

        upper 与 flat 用 Knuth 单遍最短推导计算：每个物品至多按已有有限前置定界一次，
        保证 upper/flat 始终对应真实的有限无环树，不会被可分割增益环压成非法极限。

        base 忽略可分割动作的自身时间，离散动作至少一次；unit 忽略固定开销、
        once 与取整。两者只作剪枝下界，可用队列松弛并在超过更新上限后安全退回 0。
        """
        if item in self.sources:
            return {}
        users: dict[str, set[str]] = {}
        stack = [item]
        while stack:
            name = stack.pop()
            if name in self.sources:
                continue
            self.sources[name] = self._sources(name)
            self.base[name] = self.unit[name] = self.flat[name] = math.inf
            self.upper[name] = (math.inf, math.inf)
            users.setdefault(name, set())
            for src in self.sources[name]:
                for req in src.requires:
                    if req.item not in self.sources:
                        stack.append(req.item)
                    if req.item not in self.sources or req.item in users:
                        users.setdefault(req.item, set()).add(name)

        # 阶段 1：Knuth 单遍计算有限无环树的线性上界 upper。
        new_items = set(users)
        upper_rules: list[tuple[str, _Source]] = []
        upper_wait: dict[str, list[int]] = {}
        upper_missing: list[int] = []
        ready_upper: list[tuple[float, str, tuple[float, float]]] = []

        def eval_upper(name: str, src: _Source) -> tuple[float, float]:
            if src.action is None:
                return (src.segment.fixed_cost, src.segment.unit_cost)
            entry, marginal = src.overhead, src.action.cost
            for req in src.requires:
                fee, rate = self.upper[req.item]
                entry += fee
                if req.mode == MODE_PER_USE:
                    marginal += rate * req.qty
                else:
                    entry += rate * req.qty
            if src.discrete:
                entry += marginal
            return (entry, marginal / src.effective)

        for name in new_items:
            for src in self.sources[name]:
                if src.action is None:
                    high = (src.segment.fixed_cost, src.segment.unit_cost)
                    heapq.heappush(ready_upper, (high[0] + high[1], name, high))
                    continue
                deps = {req.item for req in src.requires}
                if any(
                    dep not in new_items and not math.isfinite(sum(self.upper[dep]))
                    for dep in deps
                ):
                    continue
                pending_deps = [dep for dep in deps if dep in new_items]
                if not pending_deps:
                    high = eval_upper(name, src)
                    heapq.heappush(ready_upper, (high[0] + high[1], name, high))
                else:
                    idx = len(upper_rules)
                    upper_rules.append((name, src))
                    upper_missing.append(len(pending_deps))
                    for dep in pending_deps:
                        upper_wait.setdefault(dep, []).append(idx)

        finalized_upper: set[str] = set()
        while ready_upper:
            _, name, high = heapq.heappop(ready_upper)
            if name in finalized_upper:
                continue
            finalized_upper.add(name)
            self.upper[name] = high
            for idx in upper_wait.get(name, ()):
                upper_missing[idx] -= 1
                if not upper_missing[idx]:
                    parent, src = upper_rules[idx]
                    if parent not in finalized_upper:
                        cand = eval_upper(parent, src)
                        heapq.heappush(ready_upper, (cand[0] + cand[1], parent, cand))

        # 阶段 1b：Knuth 单遍计算不随用量增长的有限树上界 flat。
        flat_rules: list[tuple[str, _Source]] = []
        flat_wait: dict[str, list[int]] = {}
        flat_missing: list[int] = []
        ready_flat: list[tuple[float, str]] = []

        def eval_flat(src: _Source) -> float:
            if src.action is None:
                return src.segment.fixed_cost
            constant = src.overhead
            for req in src.requires:
                if req.mode == MODE_PER_USE:
                    constant += self.flat[req.item]
                else:
                    fee, rate = self.upper[req.item]
                    constant += min(self.flat[req.item], fee + rate * req.qty)
            return constant

        for name in finalized_upper:
            for src in self.sources[name]:
                if src.action is None:
                    if src.segment.unit_cost == 0:
                        heapq.heappush(ready_flat, (src.segment.fixed_cost, name))
                    continue
                if src.action.cost != 0:
                    continue
                per_use_deps = {
                    req.item for req in src.requires if req.mode == MODE_PER_USE
                }
                once_deps = {
                    req.item for req in src.requires if req.mode != MODE_PER_USE
                }
                if any(not math.isfinite(sum(self.upper[dep])) for dep in once_deps):
                    continue
                if any(
                    dep not in new_items and not math.isfinite(self.flat[dep])
                    for dep in per_use_deps
                ):
                    continue
                pending_deps = [dep for dep in per_use_deps if dep in new_items]
                if not pending_deps:
                    heapq.heappush(ready_flat, (eval_flat(src), name))
                else:
                    idx = len(flat_rules)
                    flat_rules.append((name, src))
                    flat_missing.append(len(pending_deps))
                    for dep in pending_deps:
                        flat_wait.setdefault(dep, []).append(idx)

        finalized_flat: set[str] = set()
        while ready_flat:
            cost_val, name = heapq.heappop(ready_flat)
            if name in finalized_flat:
                continue
            finalized_flat.add(name)
            self.flat[name] = cost_val
            for idx in flat_wait.get(name, ()):
                flat_missing[idx] -= 1
                if not flat_missing[idx]:
                    parent, src = flat_rules[idx]
                    if parent not in finalized_flat:
                        heapq.heappush(ready_flat, (eval_flat(src), parent))

        # 阶段 2：队列松弛计算安全下界 base 与 unit。
        pending = deque(users)
        queued = set(users)
        changes = dict.fromkeys(users, 0)
        while pending:
            name = pending.popleft()
            queued.remove(name)
            base, unit = self.base[name], self.unit[name]
            for src in self.sources[name]:
                if src.action is None:
                    base = min(base, src.segment.fixed_cost)
                    unit = min(unit, src.segment.unit_cost)
                    continue
                fixed = src.overhead + (src.action.cost if src.discrete else 0.0)
                linear = src.action.cost
                for req in src.requires:
                    fixed += self.base[req.item]
                    if req.mode == MODE_PER_USE:
                        linear += self.unit[req.item] * req.qty
                if src.discrete:
                    # 调用次数采用 ceil(calls - ε)，线性下界也留出同一容差。
                    linear *= 1 - _EPS
                base = min(base, fixed)
                unit = min(unit, linear / src.effective)
            if (base, unit) == (self.base[name], self.unit[name]):
                continue
            # 折算比例小于 1 的环可能只渐近收敛。限制的是界的优化次数，
            # 把单价下界降为零依然安全，不截断决策树。
            changes[name] += 1
            if changes[name] >= _MAX_BOUND_UPDATES:
                unit = 0.0
            self.base[name], self.unit[name] = base, unit
            for parent in users[name]:
                if parent not in queued:
                    pending.append(parent)
                    queued.add(parent)

        # 阶段 3：标记纯可分割增益环所在的强连通分量。
        self._mark_divisible_amplifying_sccs(new_items)
        return users  # 本次新建的子图中，前置物品到使用方的反向边。

    def _child_ban(
        self,
        item: str,
        src: _Source,
        child_item: str,
        once: bool,
        banned: frozenset[str],
    ) -> frozenset[str] | None:
        """返回前置子状态应携带的环禁用集合；若闭合禁止环则返回 None。"""
        if once or src.action is None:
            return _EMPTY_BAN
        track = False
        if not src.discrete:
            scc = self.div_amp_scc.get(item)
            if scc is not None and self.div_amp_scc.get(child_item) == scc:
                track = True
        if not track and src.overhead == 0.0 and src.action.cost == 0.0:
            zscc = self.zero_expand_scc.get(item)
            if zscc is not None and self.zero_expand_scc.get(child_item) == zscc:
                track = True
        if not track:
            return _EMPTY_BAN
        if child_item == item or child_item in banned:
            return None
        return banned | {item}

    def _get_exact(self, state: _State, banned: frozenset[str]) -> _Price | None:
        return self.scoped_exact.get((state, banned)) if banned else self.exact.get(state)

    def _set_exact(self, state: _State, banned: frozenset[str], price: _Price) -> None:
        if banned:
            self.scoped_exact[(state, banned)] = price
        else:
            self.exact[state] = price

    def low(self, key: _State) -> float:
        hit = self.exact.get(key)
        if hit is not None:
            return hit.cost
        name, need = key
        return max(self.base[name], self.unit[name] * need)

    def price(self, root: _State, banned: frozenset[str] = _EMPTY_BAN) -> _Price | None:
        """求不去重时最便宜的有限树。只缓存已证实的价格，与调用者路径无关。"""
        hit = self._get_exact(root, banned)
        if hit is not None:
            return hit
        if not math.isfinite(self.base[root[0]]):
            return None
        self._expand(root, banned)
        return self._get_exact(root, banned)

    def _expand(self, root: _State, root_banned: frozenset[str] = _EMPTY_BAN) -> None:
        """先按剩余预算展开，再自底向上定价（Knuth 最短推导）。

        子节点预算 = 父预算 − 动作自付 − 其余前置下界，沿边不增。最大堆
        第一次取出即得到最宽预算。再用该物品的可行上界收紧预算，仍然
        覆盖最便宜的树。所有前置已定价且总价在预算内，才允许候选入队。
        前置价格不高于父节点，同价时前置更浅，故首次出队即可安全缓存。
        """
        Node = tuple[_State, frozenset[str]]
        root_node: Node = (root, root_banned)
        caps: dict[Node, float] = {}
        rules: list[tuple[Node, _Offer, tuple[frozenset[str], ...]]] = []
        users: dict[Node, list[int]] = {}
        missing: list[int] = []
        ready: list[tuple[float, int, str, int]] = []

        def enqueue(index: int) -> None:
            node, offer, bans = rules[index]
            depth = 0
            cost = offer.own
            for idx, (key, _) in enumerate(offer.inputs):
                cban = bans[idx] if bans else _EMPTY_BAN
                child = self._get_exact(key, cban)
                assert child is not None
                cost += child.cost
                depth = max(depth, child.depth + 1)
            if cost <= caps[node]:
                # 子树深度优先于同价动作名，零成本环不可能抢在出口之前定价。
                heapq.heappush(ready, (cost, depth, offer.source.segment.action_id, index))

        stack: list[tuple[float, Node]] = [(-math.inf, root_node)]
        while stack:
            negative, node = heapq.heappop(stack)
            if node in caps:
                continue
            state, banned = node
            if banned:
                # 带禁用集时不能用无禁用上界收紧预算，避免剪掉绕环的合法替代路线。
                cap = caps[node] = -negative
            else:
                fixed, rate = self.upper[state[0]]
                upper = min(fixed + rate * state[1], self.flat[state[0]])
                cap = caps[node] = min(-negative, upper * (1 + _EPS) + _EPS)
            # 叶子不需要任何前置，等价时深度最小。特别地，免费叶子让
            # 同价的放大环（如 A → 2B → 4A）无需展开更多件数。
            offers = [
                offer for src in self.sources[state[0]]
                if (offer := src.offer(state, cap)) is not None
            ]
            leaf = min((o.own for o in offers if not o.inputs), default=math.inf)
            for offer in offers:
                child_bans: list[frozenset[str]] = []
                cyclic = False
                has_ban = False
                for (child_item, _), once in offer.inputs:
                    cban = self._child_ban(state[0], offer.source, child_item, once, banned)
                    if cban is None:
                        cyclic = True
                        break
                    if cban:
                        has_ban = True
                    child_bans.append(cban)
                if cyclic:
                    continue
                bounds = [self.low(k) for k, _ in offer.inputs]
                total = offer.own + sum(bounds)
                if total > cap or (offer.inputs and total >= leaf):
                    continue
                bans_tuple = tuple(child_bans) if has_ban else ()
                index = len(rules)
                rules.append((node, offer, bans_tuple))
                missing.append(0)
                for idx, ((key, _), bound) in enumerate(zip(offer.inputs, bounds)):
                    cban = bans_tuple[idx] if bans_tuple else _EMPTY_BAN
                    if self._get_exact(key, cban) is not None:
                        continue
                    child_node: Node = (key, cban)
                    users.setdefault(child_node, []).append(index)
                    missing[index] += 1
                    if child_node not in caps:
                        child_cap = (
                            math.inf
                            if not math.isfinite(cap)
                            else min(cap, cap - total + bound + _EPS * (1 + cap))
                        )
                        heapq.heappush(stack, (-child_cap, child_node))
                if not missing[index]:
                    enqueue(index)

        while ready:
            cost, depth, _, index = heapq.heappop(ready)
            node, offer, bans_tuple = rules[index]
            state, banned = node
            if self._get_exact(state, banned) is not None:
                continue
            self._set_exact(state, banned, _Price(cost, depth, offer, bans_tuple))
            if node == root_node:
                return
            for user in users.get(node, ()):
                missing[user] -= 1
                parent_node = rules[user][0]
                if not missing[user] and self._get_exact(parent_node[0], parent_node[1]) is None:
                    enqueue(user)

    def raw(self, state: _State, banned: frozenset[str] = _EMPTY_BAN) -> WholeChoice:
        def get_tree(st: _State, ban: frozenset[str]) -> WholeChoice | None:
            return self.scoped_trees.get((st, ban)) if ban else self.trees.get(st)

        hit = get_tree(state, banned)
        if hit is not None:
            return hit
        stack: list[tuple[_State, frozenset[str], bool]] = [(state, banned, False)]
        while stack:
            st, ban, ready = stack.pop()
            if get_tree(st, ban) is not None:
                continue
            price = self._get_exact(st, ban)
            assert price is not None
            offer = price.offer
            bans = price.child_bans
            if not ready:
                stack.append((st, ban, True))
                for idx, (child_state, _) in enumerate(offer.inputs):
                    cban = bans[idx] if bans else _EMPTY_BAN
                    if get_tree(child_state, cban) is None:
                        stack.append((child_state, cban, False))
                continue
            children = []
            for idx, (child_state, once) in enumerate(offer.inputs):
                cban = bans[idx] if bans else _EMPTY_BAN
                child = get_tree(child_state, cban)
                assert child is not None
                children.append(child._as_once if once else child)
            children_tuple = tuple(children)
            node = WholeChoice(
                item=st[0], need=st[1],
                cost=offer.own + sum(c.cost for c in children_tuple),
                variance=offer.variance + sum(c.variance for c in children_tuple),
                action_id=offer.source.segment.action_id,
                label=offer.source.segment.label,
                source=offer.source.action.source if offer.source.action else "",
                calls=offer.calls, own_cost=offer.own, own_variance=offer.variance,
                children=children_tuple, tree=True,
            )
            if ban:
                self.scoped_trees[(st, ban)] = node
            else:
                self.trees[st] = node
        built = get_tree(state, banned)
        assert built is not None
        return built

    def floor(self, offer: _Offer) -> float:
        # once 在兄弟分支中可能免费。这里只加消耗品的线性下界，
        # 忽略所有一次性前置，不能用含 once 的原始价来剪枝。
        return offer.own + sum(
            self.unit[name] * qty for (name, qty), once in offer.inputs if not once
        )

    def alternatives(self, state: _State, cap: float) -> tuple[WholeChoice, ...]:
        """只展开可能在预算内的备选。更宽的预算能复用给更窄的查询，反向须重算。"""
        cached = self.options.get(state)
        if cached is None or cached[0] < cap:
            choices = []
            for src in self.sources[state[0]]:
                if src is self.exact[state].offer.source:
                    continue
                offer = src.offer(state, cap)
                if offer is None:
                    continue
                if self.floor(offer) > cap + _EPS * (1 + cap):
                    continue
                child_bans: list[frozenset[str]] = []
                cyclic = False
                for (child_item, _), once in offer.inputs:
                    cban = self._child_ban(state[0], src, child_item, once, _EMPTY_BAN)
                    if cban is None:
                        cyclic = True
                        break
                    child_bans.append(cban)
                if cyclic:
                    continue
                if any(
                    self.price(key, cban) is None
                    for (key, _), cban in zip(offer.inputs, child_bans)
                ):
                    continue
                children = tuple(
                    self.raw(key, cban)._as_once if once else self.raw(key, cban)
                    for (key, once), cban in zip(offer.inputs, child_bans)
                )
                tree = WholeChoice(
                    item=state[0], need=state[1],
                    cost=offer.own + sum(c.cost for c in children),
                    variance=offer.variance + sum(c.variance for c in children),
                    action_id=offer.source.segment.action_id,
                    label=offer.source.segment.label,
                    source=offer.source.action.source if offer.source.action else "",
                    calls=offer.calls, own_cost=offer.own, own_variance=offer.variance,
                    children=children, tree=True,
                )
                if not any(_contains(child, state) for child in tree.children):
                    choices.append(tree)
            self.options[state] = cached = cap, tuple(choices)
        return cached[1]

    def candidates(self, state: _State, refine: bool, cap: float) -> Iterator[WholeChoice]:
        """保持原始定价与共享优惠分离，所有候选都保留未扣费的完整子树。"""
        yield self.raw(state)
        yield from self.alternatives(state, cap)
        if refine:
            yield from self.refinements(state, cap)

    def refinements(self, state: _State, cap: float) -> Iterator[WholeChoice]:
        price = self.exact[state]
        offer = price.offer
        if not offer.inputs or price.child_bans:
            return

        # 只沿已确定的原始树递归，备选来源互相依赖也不会无限递归。
        yield offer.tree(state, self.choose)
        materials = [k for k, once in offer.inputs if not once]
        if len(materials) > 1:
            # 例如重生锚的哭泣黑曜石和萤石可以共用下界入口。单独选最便宜的
            # 来源会错过共享，因此再试逐个替换一条分支，不枚举笛卡尔积。
            for key in materials:
                for alt in self.alternatives(key, cap):
                    yield offer.tree(state, lambda k: alt if k == key else self.raw(k))

    def _prime_refined(self, root: _State) -> None:
        """按原始最优树自底向上迭代填充 refined，避免深链在 choose/refinements 间递归爆栈。"""
        stack: list[tuple[_State, bool]] = [(root, False)]
        queued: set[_State] = set()
        while stack:
            st, ready = stack.pop()
            if st in self.refined:
                continue
            price = self.exact.get(st)
            if price is None:
                continue
            if not ready:
                if st in queued:
                    continue
                queued.add(st)
                if st != root:
                    stack.append((st, True))
                if not price.child_bans:
                    for key, _ in reversed(price.offer.inputs):
                        if key not in self.refined and key not in queued:
                            stack.append((key, False))
                continue
            self.choose(st)

    def choose(
        self, state: _State, exclude: frozenset[str] = frozenset(), *, refine: bool = True,
    ) -> WholeChoice:
        """先求可相加的原始价，再按子树内 once 去重后的总价比较局部备选。"""
        if refine and not exclude and state in self.refined:
            return self.refined[state]
        item, need = state
        if item in self.seen:
            return WholeChoice(item, need, None, blocked="cycle")
        self.prepare(item)
        if self.price(state) is None:
            return WholeChoice(item, need, None, blocked="missing")
        if not refine and not exclude:
            return self.raw(state)
        if refine:
            self._prime_refined(state)

        best = None
        best_cost = math.inf
        # 未排除根来源时，原始树去重只会更便宜。替换一条消耗品分支时
        # 仍用整棵树的上界，不能拿该分支单独的原价挡掉可共享的路线。
        cap = math.inf if exclude else self.exact[state].cost
        for candidate in self.candidates(state, refine, cap):
            if candidate.action_id in exclude:
                continue
            cost = _paid_cost(candidate, set()) if refine else candidate.cost
            if cost < best_cost and not any(
                _contains(c, state) for c in candidate.children
            ):
                best, best_cost = candidate, cost
        if best is None:
            return WholeChoice(item, need, None, blocked="missing")
        if not exclude and refine:
            self.refined[state] = best
        return best


def _paid_cost(node: WholeChoice, paid: set[str]) -> float:
    """只给完整候选树比价。沿用 dedupe_once_costs 的前序扣费及求和顺序，
    只有胜出的路线才需要构造带 already_paid 和方差的展示树。
    """
    stack: list[tuple[WholeChoice, bool]] = [(node, False)]
    values: list[float] = []
    while stack:
        cur, ready = stack.pop()
        if ready:
            count = len(cur.children)
            total = cur.own_cost + sum(values[-count:])
            del values[-count:]
            values.append(total)
            continue
        if cur.once:
            if cur.item in paid:
                values.append(0.0)
                continue
            paid.add(cur.item)
        if not cur.children:
            values.append(cur.own_cost)
            continue
        stack.append((cur, True))
        for child in reversed(cur.children):
            stack.append((child, False))
    return values[0]


def _contains(tree: WholeChoice, state: _State) -> bool:
    stack = [tree]
    while stack:
        cur = stack.pop()
        if (cur.item, cur.need) == state:
            return True
        stack.extend(cur.children)
    return False


def _solve_choice(
    actionset,
    curves,
    item: str,
    demand: float,
    *,
    seen: frozenset[str] = frozenset(),
    memo: dict | None = None,
    actions_by_id: dict | None = None,
    want_children: bool = False,
    exclude: frozenset[str] = frozenset(),
    refine: bool = False,
) -> WholeChoice:
    """先按 (物品, 实际需求) 解有限决策树，不把路径上的临时禁用写进共享缓存。

    seen 是调用方显式禁用的物品，各有独立的价格表。exclude 只过滤根来源。
    需求参与整次取整，不能先把它舍入到六位（例如 1.0000001 与 1）。
    同一物品的不同需求是不同状态。只有全部前置都已定价的来源才能胜出，
    因此没有出口的循环依赖不会给自己定价。
    """
    if memo is None:
        memo = {}
    banned = frozenset(seen)
    key = (_MEMO_KEY, banned)
    search = memo.get(key)
    if (
        search is None
        or search.actionset is not actionset
        or search.curves is not curves
        or search.index is not actions_by_id
    ):
        search = memo[key] = _Search(actionset, curves, actions_by_id, banned)
    node = search.choose((item, demand), exclude, refine=refine)
    return node if want_children else replace(node, children=(), tree=False)


def dedupe_once_costs(root: WholeChoice) -> WholeChoice:
    """整棵树里同名的一次性前置只收一次。

    均摊口径把整条路线的固定成本收进 `once_pool` 再按名字去重；整次口径的递归
    天然做不到——`capability:nether_access` 既是 `portal:full_frame` 的前置、
    又出现在黑曜石来源链上，各解一次就会收两遍（`dragon_egg` 实测多收 324 TU）。

    做法：**先按边际最优解出树（缓存友好），再对整棵树做一次前序去重**
    ——第一次出现的 `once` 保留原价，之后同名的置为 0 并标 `already_paid`，
    最后自底向上重算 `cost` / `variance`，保证「本动作 + Σ前置 = 总代价」仍然成立。

    这里保留整次口径的首次付费规则。同名 once 需求量不同时，后出现的
    需求不会追补差额。共享收益的局部比较由 _Search.choose 负责。
    """
    if not root.tree or root.cost is None:
        return root

    paid: set[str] = set()
    stack: list[tuple[WholeChoice, bool]] = [(root, False)]
    built: list[WholeChoice] = []
    while stack:
        node, ready = stack.pop()
        if ready:
            count = len(node.children)
            children = tuple(built[-count:])
            del built[-count:]
            if all(a is b for a, b in zip(children, node.children)):
                built.append(node)
            else:
                cost = node.own_cost + sum(child.cost or 0.0 for child in children)
                spread = node.own_variance + sum(child.variance for child in children)
                built.append(replace(node, cost=cost, variance=spread, children=children))
            continue
        if node.once and node.item in paid:
            # 已经付过：成本归零，子树也不必再算（那一份是给这条支路用的）。
            built.append(
                WholeChoice(
                    item=node.item,
                    need=node.need,
                    cost=0.0,
                    own_cost=0.0,
                    own_variance=0.0,
                    once=True,
                    already_paid=True,
                    tree=True,
                )
            )
            continue
        if node.once:
            paid.add(node.item)
        if not node.children:
            built.append(node)
            continue
        stack.append((node, True))
        for child in reversed(node.children):
            stack.append((child, False))
    return built[0]


def whole_choice(
    actionset,
    curves,
    item: str,
    demand: float,
    *,
    seen: frozenset[str] = frozenset(),
    memo: dict | None = None,
    actions_by_id: dict | None = None,
    want_children: bool = False,
    exclude: frozenset[str] = frozenset(),
) -> WholeChoice:
    """按整次调用口径求「凑够 `demand` 件」最便宜的方案（含 `once` 去重）。

    `seen` 禁用整棵树中的物品，`exclude` 仅禁用根来源。同一动作图与曲线可
    共用 `memo`。先求可相加的整次成本，再局部比较共享前置的路线，最后对
    整树去重。无论是否要 children 都使用同一棵树，保证 grade 和 plan 一致。
    """
    raw = _solve_choice(
        actionset, curves, item, demand, seen=seen, memo=memo,
        actions_by_id=actions_by_id, want_children=True, exclude=exclude, refine=True,
    )
    root = dedupe_once_costs(raw)
    return root if want_children else replace(root, children=(), tree=False)


def ranked_sources(actionset, curves, item: str, demand: float) -> list[tuple[float, WholeChoice]]:
    """按顶层动作分组，每组取实付最低者，返回 (实付价, 未扣费树)。

    排除某个根动作不改变其它候选的前置。一次枚举与逐次排除等价；
    平价时按胜出候选自身的出现次序排，不能用该动作首次出现的次序。
    """
    state = (item, demand)
    search = _Search(actionset, curves, None, frozenset())
    search.prepare(item)
    if search.price(state) is None:
        return []
    winners: dict[str, tuple[float, int, WholeChoice]] = {}
    for index, tree in enumerate(search.candidates(state, True, math.inf)):
        cost = _paid_cost(tree, set())
        old = winners.get(tree.action_id)
        if not cost < (old[0] if old else math.inf):
            continue
        if not any(_contains(c, state) for c in tree.children):
            winners[tree.action_id] = (cost, index, tree)
    return [(cost, tree) for cost, _, tree in sorted(winners.values())]


def branch_choices(
    actionset: ActionSet,
    curves: dict[str, Curve],
    item: str,
    demand: float,
    *,
    seen: frozenset[str],
    actions_by_id: dict[str, Action],
    action_ids: list[str],
    limit: int,
) -> tuple[list[tuple[float, WholeChoice]], list[str]]:
    """展开图的备选来源，返回前 limit 条未扣费树（0 为全部）和不可行的动作。

    同一组祖先限制只求一次。按曲线原顺序打破平价，保留被依赖环挡住的来源，
    但不为排在分支上限以外的可行来源制造「依赖自己」提示。
    """
    state = (item, demand)
    search = _Search(actionset, curves, actions_by_id, seen)
    users = search.prepare(item)
    price = search.price(state)
    if price is None:
        return [], action_ids
    sources = {src.segment.action_id: src for src in search.sources[item]}
    # 从根沿反向边标记能依赖回根的物品。对其余前置，有限的 base 已经
    # 证明存在出口，超预算时无需展开它们的需求状态就能排除循环。
    recursive = {item}
    pending = [item]
    while pending:
        for name in users[pending.pop()]:
            if name not in recursive:
                recursive.add(name)
                pending.append(name)

    blocked = []
    # 最大堆堆顶是当前末名，只有确定可行的实付价才能作为上界。
    kept: list[tuple[float, int, WholeChoice]] = []
    for index, action_id in enumerate(action_ids):
        src = sources.get(action_id)
        offer = src.offer(state, math.inf) if src is not None else None
        if offer is None or any(
            not math.isfinite(search.base[key[0]]) for key, _ in offer.inputs
        ):
            blocked.append(action_id)
            continue
        cap = -kept[0][0] if limit and len(kept) == limit else math.inf
        too_high = search.floor(offer) > cap + _EPS * (1 + cap)
        child_bans: list[frozenset[str]] = []
        cyclic = False
        for (child_item, _), once in offer.inputs:
            cban = search._child_ban(item, src, child_item, once, _EMPTY_BAN)
            if cban is None:
                cyclic = True
                break
            child_bans.append(cban)
        if cyclic or any(
            search.price(key, cban) is None or _contains(search.raw(key, cban), state)
            for (key, _), cban in zip(offer.inputs, child_bans)
            if not too_high or key[0] in recursive
        ):
            blocked.append(action_id)
            continue
        if too_high:
            continue
        # 与 choose 相同，只有原始最优动作会继续尝试共享前置的替换。
        children = tuple(
            search.raw(key, cban)._as_once if once else search.raw(key, cban)
            for (key, once), cban in zip(offer.inputs, child_bans)
        )
        tree = WholeChoice(
            item=state[0], need=state[1],
            cost=offer.own + sum(c.cost for c in children),
            variance=offer.variance + sum(c.variance for c in children),
            action_id=offer.source.segment.action_id,
            label=offer.source.segment.label,
            source=offer.source.action.source if offer.source.action else "",
            calls=offer.calls, own_cost=offer.own, own_variance=offer.variance,
            children=children, tree=True,
        )
        cost = _paid_cost(tree, set())
        if src is price.offer.source:
            for alt in search.refinements(state, cap):
                paid = _paid_cost(alt, set())
                if paid < cost and not any(_contains(c, state) for c in alt.children):
                    tree, cost = alt, paid
        entry = (-cost, -index, tree)
        if limit and len(kept) == limit:
            heapq.heappushpop(kept, entry)
        else:
            heapq.heappush(kept, entry)
    return [(-cost, tree) for cost, _, tree in sorted(kept, reverse=True)], blocked


def whole_choices(
    actionset,
    curves,
    item: str,
    demand: float,
    *,
    limit: int = 3,
) -> list[WholeChoice]:
    """返回每个顶层动作的最佳路线，只为展示的路线生成去重后的决策树。"""
    if limit <= 1:
        choice = whole_choice(actionset, curves, item, demand, want_children=True)
        return [choice] if choice.feasible else []
    ranked = ranked_sources(actionset, curves, item, demand)
    return [dedupe_once_costs(tree) for _, tree in ranked[:limit]]


def to_step_tree(choice: WholeChoice, *, depth: int = 32) -> "Step":
    """把整次口径的取舍转成路线图用的 `Step` 树。

    `Step.unit_cost` 取等效单价（整次成本 ÷ 需求），`whole_calls` 记住实际
    要完整执行几次——图据此显示「整次调用 = 52.22 TU」，而不是「9.44 × 0.54」。
    `depth` 只控制**展示**层：超出的节点不展开明细，成本仍然已经计入。
    """
    from .explain import Step

    children = (
        tuple(to_step_tree(child, depth=depth - 1) for child in choice.children)
        if depth > 0
        else ()
    )
    need = choice.need
    cost = choice.cost or 0.0
    return Step(
        item=choice.item,
        action_id=choice.action_id,
        unit_cost=(cost / need) if need > 0 else 0.0,
        need=need,
        calls=choice.calls or need,
        subtotal=cost,
        label=choice.label,
        source=choice.source,
        children=children,
        note=(
            "链上游已付过，这里不再计费"
            if choice.already_paid
            else (
                "展开到深度上限，成本已计入"
                if depth <= 0 and choice.children
                else ""
            )
        ),
        # 本动作自身那部分；`children` 的 `subtotal` 与之相加正好等于 `subtotal`。
        own_unit_cost=(choice.own_cost / need) if need > 0 else 0.0,
        # 整棵树都是整次口径：`whole_calls` 非 0 让展示层统一用「整次调用」措辞，
        # 不再把递归取整后的成本拆成「单价」。
        whole_calls=choice.calls,
    )
