"""标签表：把上游 `facts/tag.jsonl` 读成「注册表 → 标签 → 成员」。

## 为什么要

两处都要它：

- 战利品表里的 `tag` 条目（如苦力怕掉唱片）要展开成物品，否则整条被跳过；
- 交易集的 `trades_ref: "#minecraft:armorer/level_1"` 指向 `minecraft:villager_trade`
  注册表里的标签，不展开就不知道某职业某等级卖什么。

## 形状

```json
{"payload": {"tag": "minecraft:armorer/level_1", "registry": "minecraft:villager_trade",
             "values": ["minecraft:armorer/1/..."], "nested": ["#minecraft:..."],
             "replace": false}}
```

`values` 里也可能出现 `#` 开头的嵌套引用，`nested` 是上游单独挑出来的那部分。
两者都收，展开时递归，带环检测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from datapack_canon.contracts.facts import FactRowError, iter_rows
from datapack_canon.pack.tag import TagRow, TagTable, normalize_row

ITEM_REGISTRY = "minecraft:item"
TRADE_REGISTRY = "minecraft:villager_trade"


class TagError(ValueError):
    """标签表不可用。"""


@dataclass
class TagSet:
    """`registry → tag id → 成员（含嵌套引用）`。

    归一与展开在 `datapack_canon.pack.tag.TagTable`。这里保留 `by_registry`
    形状，因为调用方与测试都按这个形状构造。
    """

    by_registry: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    _table: TagTable = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._table = TagTable(
            TagRow(registry=registry, tag=tag, members=tuple(members))
            for registry, tags in self.by_registry.items()
            for tag, members in tags.items()
        )

    def members(self, tag: str, *, registry: str = ITEM_REGISTRY) -> tuple[str, ...]:
        """标签的成员，嵌套引用不展开。找不到时返回空元组。"""
        return self._table.members(registry, tag)

    def expand(self, tag: str, *, registry: str = ITEM_REGISTRY) -> tuple[str, ...]:
        """递归展开成最终成员，去重并保持首次出现顺序。"""
        return self._table.expand(registry, tag)

    def resolve_ref(self, ref: str, *, registry: str = ITEM_REGISTRY) -> tuple[str, ...]:
        """`#tag` 或普通 ID → 成员列表。非引用原样返回单元素元组。"""
        if ref.startswith("#"):
            return self.expand(ref[1:], registry=registry)
        return (ref,)

    def __len__(self) -> int:
        return sum(len(tags) for tags in self.by_registry.values())


def load(path: Path) -> TagSet:
    """读 `tag.jsonl`。文件不存在时返回空集合——调用方据此判断「没有标签数据」。"""
    path = Path(path)
    if not path.exists():
        return TagSet()
    by_registry: dict[str, dict[str, tuple[str, ...]]] = {}
    try:
        for row in iter_rows(path):
            normalized = normalize_row(row.get("payload"))
            if normalized is None:
                continue
            by_registry.setdefault(normalized.registry, {})[normalized.tag] = normalized.members
    except FactRowError as exc:
        raise TagError(str(exc)) from exc
    return TagSet(by_registry=by_registry)
