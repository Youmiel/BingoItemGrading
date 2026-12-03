"""路线图的显示数据结构。

实现已上提到 `datapack_canon.render.path_graph`；这里保留历史导入路径。
图仍由 `adapter.to_path_graph()` 从本项目的 `PathTree` 构造。
"""

from __future__ import annotations

from datapack_canon.render.path_graph import PathGraph

__all__ = ["PathGraph"]
