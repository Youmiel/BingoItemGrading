"""附魔定义与概率（26.x 数据包）。

附魔是**数据驱动**的：数据包 `data/<ns>/enchantment/*.json` 给出
`weight` / `min_cost` / `max_cost` / `max_level` / `supported_items` /
`exclusive_set`，标签表（`minecraft:enchantment` 与 `minecraft:item`）给出
`#minecraft:on_random_loot`、`#minecraft:tradeable` 这类集合。本模块不手写
附魔数字，只复现原版的两条选择规则：

1. `EnchantRandomlyFunction`（`enchant_randomly`）：把 `options` 展开成候选
   集合；对非书物品按 `supported_items` 过滤（`only_compatible` 缺省 true），
   然后**均匀**抽一个。书（`minecraft:book`）不筛兼容。
2. `EnchantmentHelper.selectEnchantment`（附魔台与 `enchant_with_levels`）：
   按物品的 `minecraft:enchantable` 值调整等级，用 `min_cost`/`max_cost`
   筛出每个附魔可用的最高等级，再按 `weight` 抽第一个；随后按原版
   `while (nextInt(50) <= cost)` 的概率追加以互斥集合过滤后的附魔。
   这部分是蒙特卡洛模拟（固定种子、结果确定），只用于估计概率。

`enchant_with_levels` 与附魔台的不同在于等级来源：前者由战利品表给出
（整数或 uniform 分布），后者由 `EnchantmentMenu` 的
`getEnchantmentCost` 按书架数与槽位算出。书架满 15 个时，第三槽（slot 2）
的成本恒为 30，这也是本项目建模的常规附魔台路线。
"""

from __future__ import annotations

import json
import math
import random
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

from . import paths
from .tags import TagSet

ENCHANTMENT_REGISTRY = "minecraft:enchantment"
ITEM_REGISTRY = "minecraft:item"
IN_ENCHANTING_TABLE_TAG = "#minecraft:in_enchanting_table"

# 模拟次数：4000 次对概率的估计误差约 1/sqrt(4000) ≈ 0.016（绝对），
# 对 1/p 的期望次数足够用；附魔台尝试次数用更多次数以降低尾部误差。
DEFAULT_TRIALS = 4000
TABLE_TRIALS = 8000


def _cost_pair(node: object) -> tuple[int, int]:
    """`Cost` 的 JSON（`{base, per_level_above_first}`）→ `(base, per_level)`。"""
    if isinstance(node, (int, float)):
        return int(node), 0
    if not isinstance(node, dict):
        return 0, 0
    base = node.get("base", node.get("value", 0))
    per = node.get("per_level_above_first", 0)
    return (
        int(base) if isinstance(base, (int, float)) else 0,
        int(per) if isinstance(per, (int, float)) else 0,
    )


def _resolve_refs(
    value: object, tags: TagSet | None, registry: str
) -> tuple[str, ...]:
    """展开一个 HolderSet：字符串可带 `#`（标签）或不带（单个 ID），数组逐项展开。"""
    refs: list[str] = []
    if isinstance(value, str):
        refs.append(value)
    elif isinstance(value, dict):
        ident = value.get("id")
        if isinstance(ident, str):
            refs.append(ident)
    elif isinstance(value, (list, tuple)):
        for entry in value:
            if isinstance(entry, dict):
                ident = entry.get("id")
                if isinstance(ident, str):
                    refs.append(ident)
            elif isinstance(entry, str):
                refs.append(entry)
    out: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        resolved: tuple[str, ...]
        if ref.startswith("#"):
            if tags is None:
                resolved = ()
            else:
                try:
                    resolved = tuple(tags.resolve_ref(ref, registry=registry))
                except Exception:
                    resolved = ()
        else:
            resolved = (ref,)
        for member in resolved:
            if member not in seen:
                seen.add(member)
                out.append(member)
    return tuple(out)


@dataclass(frozen=True)
class EnchantmentDef:
    """一条附魔定义（来自数据包）。"""

    id: str
    weight: int
    max_level: int
    min_cost_base: int
    min_cost_per_level: int
    max_cost_base: int
    max_cost_per_level: int
    anvil_cost: int
    supported_items: frozenset[str]
    primary_items: frozenset[str] | None
    exclusive_set: frozenset[str]

    def min_cost(self, level: int) -> int:
        return self.min_cost_base + self.min_cost_per_level * (level - 1)

    def max_cost(self, level: int) -> int:
        return self.max_cost_base + self.max_cost_per_level * (level - 1)

    def supports(self, item_id: str) -> bool:
        return item_id in self.supported_items

    def is_primary(self, item_id: str) -> bool:
        """原版 `isPrimaryItem`：必须在 supported 里，且 primaryItems 为空或在其中。"""
        if item_id not in self.supported_items:
            return False
        return self.primary_items is None or item_id in self.primary_items


def _parse_def(eid: str, doc: dict, tags: TagSet | None) -> EnchantmentDef:
    min_base, min_per = _cost_pair(doc.get("min_cost"))
    max_base, max_per = _cost_pair(doc.get("max_cost"))
    weight = doc.get("weight", 1)
    max_level = doc.get("max_level", 1)
    anvil_cost = doc.get("anvil_cost", 0)
    supported = frozenset(
        _resolve_refs(doc.get("supported_items"), tags, ITEM_REGISTRY)
    )
    primary: frozenset[str] | None = None
    if "primary_items" in doc:
        primary = frozenset(
            _resolve_refs(doc.get("primary_items"), tags, ITEM_REGISTRY)
        )
    exclusive = frozenset(
        _resolve_refs(doc.get("exclusive_set"), tags, ENCHANTMENT_REGISTRY)
    )
    return EnchantmentDef(
        id=eid,
        weight=int(weight) if isinstance(weight, (int, float)) else 1,
        max_level=int(max_level) if isinstance(max_level, (int, float)) else 1,
        min_cost_base=min_base,
        min_cost_per_level=min_per,
        max_cost_base=max_base,
        max_cost_per_level=max_per,
        anvil_cost=int(anvil_cost) if isinstance(anvil_cost, (int, float)) else 0,
        supported_items=supported,
        primary_items=primary,
        exclusive_set=exclusive,
    )


def _load_enchantable(path: Path | None) -> dict[str, int]:
    """从上游 `facts/components.jsonl` 读物品的 `minecraft:enchantable.value`。"""
    out: dict[str, int] = {}
    if path is None or not path.exists():
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = row.get("payload") if isinstance(row, dict) else None
        if not isinstance(payload, dict):
            continue
        item = payload.get("item")
        components = payload.get("components")
        if not isinstance(item, str) or not isinstance(components, dict):
            continue
        ench = components.get("minecraft:enchantable")
        if isinstance(ench, dict):
            value = ench.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out.setdefault(item, int(value))
    return out


@dataclass
class EnchantmentCatalog:
    """附魔定义表 + 标签 + 概率计算（带缓存）。"""

    defs: dict[str, EnchantmentDef] = field(default_factory=dict)
    enchantable: dict[str, int] = field(default_factory=dict)
    tags: TagSet | None = None
    _cache: dict[tuple, tuple[float, dict[str, float]]] = field(
        default_factory=dict, repr=False
    )

    # ------------------------------------------------------------ 查询

    def resolve_options(self, options: object) -> tuple[str, ...]:
        """把 `options`（标签、ID 列表或字符串）解析为已知附魔 ID 的有序元组。"""
        if options is None:
            return tuple(self.defs)
        raw: list[str] = []
        if isinstance(options, str):
            raw = [options]
        elif isinstance(options, (list, tuple)):
            for entry in options:
                if isinstance(entry, str):
                    raw.append(entry)
                elif isinstance(entry, dict):
                    ident = entry.get("id")
                    if isinstance(ident, str):
                        raw.append(ident)
        else:
            return ()
        out: list[str] = []
        seen: set[str] = set()
        for ref in raw:
            if ref.startswith("#"):
                members: tuple[str, ...] = ()
                if self.tags is not None:
                    try:
                        members = tuple(
                            self.tags.resolve_ref(ref, registry=ENCHANTMENT_REGISTRY)
                        )
                    except Exception:
                        members = ()
                resolved = members
            else:
                resolved = (ref,)
            for member in resolved:
                if member in self.defs and member not in seen:
                    seen.add(member)
                    out.append(member)
        return tuple(out)

    def compatible(self, a: str, b: str) -> bool:
        """`Enchantment.areCompatible`：不同附魔且不在彼此互斥集合里。"""
        if a == b:
            return False
        da = self.defs.get(a)
        db = self.defs.get(b)
        if da is not None and b in da.exclusive_set:
            return False
        if db is not None and a in db.exclusive_set:
            return False
        return True

    def enchantable_value(self, item_id: str) -> int:
        return int(self.enchantable.get(item_id, 0))

    def random_enchantment_probabilities(
        self,
        *,
        options: object,
        item_id: str,
        is_book: bool = False,
        only_compatible: bool = True,
    ) -> dict[str, float]:
        """`enchant_randomly` 的附魔分布：候选集合内**均匀**，每项概率 1/N。"""
        candidates = list(self.resolve_options(options))
        if not is_book and only_compatible:
            candidates = [
                eid
                for eid in candidates
                if self.defs[eid].supports(item_id)
            ]
        if not candidates:
            return {}
        probability = 1.0 / len(candidates)
        return {eid: probability for eid in candidates}

    # ------------------------------------------------------------ 原版选择模拟

    def _weighted_pick(
        self, available: list[tuple[str, int]], rng: random.Random
    ) -> tuple[str, int]:
        total = sum(self.defs[eid].weight for eid, _ in available)
        if total <= 0:
            return available[0]
        roll = rng.randrange(total)
        acc = 0
        for eid, level in available:
            acc += self.defs[eid].weight
            if roll < acc:
                return eid, level
        return available[-1]

    def _available(
        self,
        value: int,
        item_id: str,
        is_book: bool,
        pool_ids: tuple[str, ...],
    ) -> list[tuple[str, int]]:
        """`getAvailableEnchantmentResults`：每个候选附魔取最高可行等级。"""
        out: list[tuple[str, int]] = []
        for eid in pool_ids:
            d = self.defs.get(eid)
            if d is None:
                continue
            if not (is_book or d.is_primary(item_id)):
                continue
            for level in range(d.max_level, 0, -1):
                if d.min_cost(level) <= value <= d.max_cost(level):
                    out.append((eid, level))
                    break
        return out

    def _select_once(
        self,
        rng: random.Random,
        cost: int,
        item_id: str,
        is_book: bool,
        pool_ids: tuple[str, ...],
        enchantable: int,
        available_by_level: dict[int, list[tuple[str, int]]] | None = None,
    ) -> list[str]:
        """一次 `EnchantmentHelper.selectEnchantment`。返回被选中的附魔 ID 列表。

        **与原版的已知差异（未实现）**：`EnchantmentMenu#getEnchantmentList` 在
        附魔目标是 `minecraft:book`、且结果列表多于 1 个附魔时，会随机移除其中一个
        （`if (itemStack.is(Items.BOOK) && list.size() > 1) list.remove(random)`)；
        本函数只返回 `selectEnchantment` 的完整结果，没有这一步。
        当前附魔台路线只对铁/钻石**工具**求概率（`is_book=False`），书不走该路径；
        若以后把书作为附魔台目标，必须补上该移除逻辑。
        注意 `select_distribution(is_book=True)` 另用于战利品 `enchant_with_levels` / 交易
        模拟，那边的原版 `enchantItem` 并没有这一步（也不要误加进去）。
        """
        if enchantable <= 0:
            return []
        value = int(cost)
        value += 1 + rng.randrange(enchantable // 4 + 1) + rng.randrange(
            enchantable // 4 + 1
        )
        span = (rng.random() + rng.random() - 1.0) * 0.15
        value = max(1, int(math.floor(value + value * span + 0.5)))
        # 同一轮分布采样中，候选池只取决于调整后的等级。后续过滤创建新列表。
        available = available_by_level.get(value) if available_by_level is not None else None
        if available is None:
            available = self._available(value, item_id, is_book, pool_ids)
            if available_by_level is not None:
                available_by_level[value] = available
        results: list[tuple[str, int]] = []
        if available:
            results.append(self._weighted_pick(available, rng))
            while rng.randrange(50) <= value:
                if results:
                    last = results[-1][0]
                    available = [
                        entry
                        for entry in available
                        if self.compatible(last, entry[0])
                    ]
                if not available:
                    break
                results.append(self._weighted_pick(available, rng))
                value //= 2
        return [eid for eid, _ in results]

    def select_distribution(
        self,
        *,
        item_id: str,
        cost: int | Callable[[random.Random], int | None],
        is_book: bool = False,
        options: object = None,
        trials: int = DEFAULT_TRIALS,
        key: str = "",
    ) -> tuple[float, dict[str, float]]:
        """模拟 `selectEnchantment`，返回 `(至少附上一个附魔的概率, 各附魔出现概率)`。

        概率是**每次调用**的无条件概率：`P(附魔 E 出现)`，不要求结果非空。
        因此「期望件数」直接乘该概率即可。`cost` 可为固定等级或采样函数
        （返回 `None` 表示这一槽位不可用，跳过本次尝试）。

        这里**不包含**附魔台「以书为目标时随机移除一个附魔」的步骤（原版只在
        `EnchantmentMenu#getEnchantmentList` 里做）；详见 `_select_once` 的注释。
        """
        pool_ids = self.resolve_options(options)
        if not pool_ids:
            return 0.0, {}
        # 候选池里不兼容该物品的附魔（`isPrimaryItem` 为假）与本次模拟无关，
        # 先筛掉：附魔台池 36 个，对一把工具通常只剩个位数。
        if not is_book:
            pool_ids = tuple(
                eid
                for eid in pool_ids
                if self.defs[eid].is_primary(item_id)
            )
            if not pool_ids:
                return 0.0, {}
        enchantable = self.enchantable_value(item_id)
        cost_desc = "callable" if callable(cost) else str(cost)
        memo_key = ("select", item_id, is_book, pool_ids, cost_desc, trials, key)
        cached = self._cache.get(memo_key)
        if cached is not None:
            return cached
        if enchantable <= 0:
            result = (0.0, {})
            self._cache[memo_key] = result
            return result

        seed_material = f"{item_id}|{is_book}|{cost_desc}|{key}|{trials}"
        rng = random.Random(zlib.crc32(seed_material.encode("utf-8")))
        success = 0
        counts: dict[str, int] = {}
        available_by_level: dict[int, list[tuple[str, int]]] = {}
        for _ in range(max(1, int(trials))):
            if callable(cost):
                trial_cost = cost(rng)
                if trial_cost is None:
                    continue
            else:
                trial_cost = cost
            picked = self._select_once(
                rng, trial_cost, item_id, is_book, pool_ids, enchantable, available_by_level
            )
            if picked:
                success += 1
                for eid in set(picked):
                    counts[eid] = counts.get(eid, 0) + 1
        total = float(max(1, int(trials)))
        result = (
            success / total,
            {eid: count / total for eid, count in counts.items()},
        )
        self._cache[memo_key] = result
        return result

    # ------------------------------------------------------------ 附魔台

    def enchantment_cost(self, rng: random.Random, slot: int, bookcases: int) -> int:
        """`EnchantmentHelper.getEnchantmentCost`：某槽位需要的经验等级门槛。"""
        bookcases = min(max(int(bookcases), 0), 15)
        selected = (
            rng.randrange(8)
            + 1
            + (bookcases >> 1)
            + rng.randrange(bookcases + 1)
        )
        if slot == 0:
            return max(selected // 3, 1)
        if slot == 1:
            return selected * 2 // 3 + 1
        return max(selected, bookcases * 2)

    def table_enchant_probability(
        self,
        item_id: str,
        enchant_id: str,
        *,
        bookshelves: int = 15,
        slot: int = 2,
        trials: int = TABLE_TRIALS,
    ) -> float:
        """附魔台单次操作（点某个槽位）出现目标附魔的概率。"""
        bookshelves = min(max(int(bookshelves), 0), 15)

        def cost_sampler(rng: random.Random) -> int | None:
            if slot == 2 and bookshelves == 15:
                # 第三槽：max(selected, 15*2) 恒为 30。
                return 30
            value = self.enchantment_cost(rng, slot, bookshelves)
            if value < slot + 1:
                return None
            return value

        _, probs = self.select_distribution(
            item_id=item_id,
            cost=cost_sampler,
            is_book=False,
            options=IN_ENCHANTING_TABLE_TAG,
            trials=trials,
            key=f"table:{bookshelves}:{slot}",
        )
        return probs.get(enchant_id, 0.0)

    def table_attempts(
        self,
        item_id: str,
        enchant_id: str,
        *,
        bookshelves: int = 15,
        slot: int = 2,
        trials: int = TABLE_TRIALS,
    ) -> float:
        """反复附魔直到目标附魔出现的期望尝试次数（1 / 单次概率）。

        仅适用于工具类附魔目标；`minecraft:book` 在附魔台会被随机移除一个附魔，
        本模拟未实现（见 `_select_once` 注释），不要直接对书调用。
        """
        probability = self.table_enchant_probability(
            item_id,
            enchant_id,
            bookshelves=bookshelves,
            slot=slot,
            trials=trials,
        )
        if probability <= 0.0:
            return math.inf
        return 1.0 / probability

    def expected_random_book_price(
        self, price_model: dict, *, options: object = "#minecraft:tradeable"
    ) -> float | None:
        """`enchant_randomly` 交易报价一本随机附魔书的期望绿宝石价。

        原版 `EnchantRandomlyFunction#enchantItem` 设置附加价格：
        `2 + random(5 + 10·level) + 3·level`（`nextInt(n)` 期望 `(n-1)/2`），
        其中附魔在 `options` 标签内**均匀**抽取、`level` 在 `1..maxLevel` 均匀抽取，
        宝藏附魔（`double_trade_price`）价格翻倍，最后若有 `clamp` 则截顶。

        注意这与「指定某一附魔（如精准采集）的单价」不同：后者只看该附魔的
        等级范围；反复买书直到出现目标附魔的期望总价 = 期望购买次数 × 本文结果
        （Wald 等式，失败的书也要付钱）。26.3 的 `#minecraft:tradeable` 平均约为
        21.2 绿宝石/本，而不是 RA `wants` 区间 5–64 的中点 35。
        """
        if not isinstance(price_model, dict):
            return None
        if str(price_model.get("kind") or "") != "enchant_randomly":
            return None
        ids = self.resolve_options(options)
        if not ids:
            return None
        doubled = self._double_trade_price_tags(price_model)
        clamp = price_model.get("clamp")
        total = 0.0
        count = 0
        for eid in ids:
            defn = self.defs.get(eid)
            if defn is None:
                continue
            max_level = max(1, int(defn.max_level))
            price = sum(
                2.0 + (5 + 10 * lv - 1) / 2.0 + 3.0 * lv
                for lv in range(1, max_level + 1)
            ) / max_level
            if eid in doubled:
                price *= 2.0
            if isinstance(clamp, (int, float)):
                price = min(price, float(clamp))
            total += price
            count += 1
        if count == 0:
            return None
        return total / count

    def max_level(self, enchant_id: str) -> int:
        """附魔的最大等级（没有定义时按 1）。"""
        defn = self.defs.get(enchant_id)
        return max(1, int(defn.max_level)) if defn is not None else 1

    def expected_enchant_price(
        self,
        price_model: dict,
        enchant_id: str,
        *,
        level: int | None = None,
    ) -> float | None:
        """指定附魔（如精准采集）作为交易书内容时的期望绿宝石价。

        - `level` 不给：该附魔等级在 `1..maxLevel` 均匀抽取时的平均价；
        - `level` 给定：只计算该等级的价（指定等级交易书用）。
        与 `expected_random_book_price`（随机买一本书的平均价）不同。
        精准采集只有 1 级 → 12 绿宝石。
        """
        if not isinstance(price_model, dict):
            return None
        if str(price_model.get("kind") or "") != "enchant_randomly":
            return None
        defn = self.defs.get(enchant_id)
        if defn is None:
            return None
        max_level = self.max_level(enchant_id)
        levels = [int(level)] if level is not None else list(range(1, max_level + 1))
        price = sum(
            2.0 + (5 + 10 * lv - 1) / 2.0 + 3.0 * lv for lv in levels
        ) / len(levels)
        if enchant_id in self._double_trade_price_tags(price_model):
            price *= 2.0
        clamp = price_model.get("clamp")
        if isinstance(clamp, (int, float)):
            price = min(price, float(clamp))
        return price

    def _double_trade_price_tags(self, price_model: dict) -> frozenset[str]:
        doubled_by = price_model.get("doubled_by")
        if not isinstance(doubled_by, str) or self.tags is None:
            return frozenset()
        name = doubled_by.lstrip("#")
        try:
            members = self.tags.expand(name, registry=ENCHANTMENT_REGISTRY)
        except Exception:
            return frozenset()
        return frozenset(members)


def conditional_enchanted_options(conditional: object) -> object | None:
    """从交易/战利品的 `conditional.given_item_modifier` 里取 `enchant_randomly` 的 options。"""
    if not isinstance(conditional, dict):
        return None
    modifiers = conditional.get("given_item_modifier")
    if not isinstance(modifiers, list):
        return None
    for modifier in modifiers:
        if not isinstance(modifier, dict):
            continue
        kind = str(modifier.get("type") or modifier.get("function") or "")
        if kind.endswith("enchant_randomly"):
            return modifier.get("options")
    return None


def levels_sampler(levels: object) -> Callable[[random.Random], int] | None:
    """`enchant_with_levels` 的 `levels`（整数或 uniform 分布）→ 采样函数。"""
    if isinstance(levels, (int, float)) and not isinstance(levels, bool):
        fixed = int(levels)
        return lambda _rng: fixed
    if not isinstance(levels, dict):
        return None
    kind = str(levels.get("type") or "")
    if kind.endswith("uniform"):
        low = levels.get("min_inclusive", levels.get("min"))
        high = levels.get("max_inclusive", levels.get("max"))
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            lo, hi = int(low), int(high)
            return lambda rng: rng.randint(lo, hi)
    if kind.endswith("constant") or "value" in levels:
        value = levels.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            fixed = int(value)
            return lambda _rng: fixed
    return None


def load_from(
    datapack_data: Path,
    *,
    tags: TagSet | None = None,
    components_path: Path | None = None,
) -> EnchantmentCatalog:
    """从数据包 `data/` 根目录加载附魔定义与物品附魔能力。"""
    data = Path(datapack_data)
    defs: dict[str, EnchantmentDef] = {}
    if data.is_dir():
        for namespace_dir in sorted(p for p in data.iterdir() if p.is_dir()):
            enchant_dir = namespace_dir / "enchantment"
            if not enchant_dir.is_dir():
                continue
            for path in sorted(enchant_dir.glob("*.json")):
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(doc, dict):
                    continue
                eid = f"{namespace_dir.name}:{path.stem}"
                defs[eid] = _parse_def(eid, doc, tags)
    return EnchantmentCatalog(
        defs=defs,
        enchantable=_load_enchantable(components_path),
        tags=tags,
    )


def _default_pack() -> str | None:
    """默认数据包版本：`data/upstream/` 下唯一的包目录（与 `mining_facts` 同口径）。"""
    root = paths.UPSTREAM_ROOT
    if not root.exists():
        return None
    packs = sorted(p.name for p in root.iterdir() if p.is_dir())
    return packs[-1] if packs else None


@lru_cache(maxsize=4)
def load(pack: str | None = None) -> EnchantmentCatalog:
    """加载指定版本（缺省为默认包）的附魔目录。

    数据缺失时返回空目录（调用方按「无附魔数据」处理，不静默编造数字）。
    """
    label = pack or _default_pack()
    if label is None:
        return EnchantmentCatalog()
    datapack = paths.datapack(label)
    if not datapack.exists:
        return EnchantmentCatalog()
    from . import tags as tags_module

    tag_resolved = paths.tag_facts(label)
    tags = tags_module.load(tag_resolved.path) if tag_resolved.exists else None
    components = paths.components_facts(label)
    return load_from(
        datapack.path,
        tags=tags,
        components_path=components.path if components.exists else None,
    )


# ---------------------------------------------------------------- 精准采集能力命名

SILK_TOUCH_ID = "minecraft:silk_touch"
SILK_TOOL_CLASSES = ("pickaxe", "axe", "shovel", "hoe")
SILK_TOOL_TIERS = ("wood", "stone", "iron", "diamond")
TIER_RANK = {"wood": 0, "stone": 1, "iron": 2, "diamond": 3}

# 精准采集工具能力：(物品 ID, 工具类别, 材质等级)。金工具的挖掘等级等同木。
# 只列当前有来源的工具：金工具来自箱子（废弃传送门等），铁/钻石工具来自附魔台或铁砧。
SILK_TOOL_SPECS: tuple[tuple[str, str, str], ...] = tuple(
    (f"minecraft:{prefix}_{tool_class}", tool_class, tier)
    for prefix, tier in (("golden", "wood"), ("iron", "iron"), ("diamond", "diamond"))
    for tool_class in SILK_TOOL_CLASSES
)
SILK_TOOL_BY_ITEM: dict[str, tuple[str, str]] = {
    item: (tool_class, tier) for item, tool_class, tier in SILK_TOOL_SPECS
}
SILK_TOOL_ITEMS = frozenset(SILK_TOOL_BY_ITEM)


def enchanted_book_capability(enchant_id: str, level: int | None = None) -> str:
    """任意附魔书能力键；`level` 给出时表示精确等级（`@N`）。"""
    base = f"capability:enchanted_book:{enchant_id}"
    return f"{base}@{int(level)}" if level is not None else base


SILK_BOOK_CAPABILITY = enchanted_book_capability(SILK_TOUCH_ID)


def silk_tool_capability(tool_item: str) -> str:
    """具体一把带精准采集的工具能力键。"""
    return f"capability:silk_tool:{tool_item}"


def silk_need_capability(tool_class: str, tier: str) -> str:
    """「满足某工具类别 + 材质等级需求的精准采集工具」能力键。"""
    return f"capability:silk_need:{tool_class}:{tier}"


def silk_capability_for_loot(output_item: str, enchant_id: str) -> str | None:
    """战利品附魔变体 → 可消费的精准采集能力；其它附魔暂不接入。"""
    if enchant_id != SILK_TOUCH_ID:
        return None
    if output_item == "minecraft:enchanted_book":
        return SILK_BOOK_CAPABILITY
    if output_item in SILK_TOOL_ITEMS:
        return silk_tool_capability(output_item)
    return None


def silk_loot_capability_yields(
    enchanted: dict[str, dict[str, float]], *, scale: float = 1.0
) -> dict[str, float]:
    """一组附魔变体期望（输出物品 → {附魔: 每次触发件数}）→ 精准采集能力产出。

    除了具体工具能力，还把每把工具能泛化满足的 `silk_need` 能力直接聚合成
    产出：同一行走一次箱子可能同时出多个不同工具（金斧/金镐/金锹/金钼），
    它们对「任意精准采集工具」需求是可相加的（1 − Π(1−p) 的期望件数之和），
    只给具体工具能力会让求解器只能按单一工具（最稀的那把）报价，高估 3–4 倍。
    """
    out: dict[str, float] = {}

    def add(cap: str, amount: float) -> None:
        if amount > 0:
            out[cap] = out.get(cap, 0.0) + amount

    for output_item, dist in enchanted.items():
        if not isinstance(dist, dict):
            continue
        for eid, raw in dist.items():
            amount = float(raw) * scale
            cap = silk_capability_for_loot(output_item, eid)
            if cap is None or amount <= 0:
                continue
            add(cap, amount)
            spec = SILK_TOOL_BY_ITEM.get(output_item)
            if spec is None:
                continue
            tool_class, tool_tier = spec
            rank = TIER_RANK[tool_tier]
            for need_class in (tool_class, "any"):
                for need_tier in SILK_TOOL_TIERS:
                    if TIER_RANK[need_tier] <= rank:
                        add(silk_need_capability(need_class, need_tier), amount)
    return out
