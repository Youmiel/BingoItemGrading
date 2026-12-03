"""把 `PathGraph` 渲染成 DOT / SVG（re-export）。

实现已上提到 `datapack_canon.render.dot`，与 RecipeAnalysis 共用同一份。
本侧的两处扩展（`info["html"]` 的 HTML-like label、`info["border"]` 的边框配色）
由共享实现通过节点 dict 的可选键支持；紧凑布局与 target 沉底等样式开关在
`options.PathOptions` 上。

HTML 外壳由本包的 `html.py` 负责，保留本项目的「路线对照表」，不复用上游
`render_html` 的折叠统计。
"""

from __future__ import annotations

from datapack_canon.render.dot import build_dot, dot_to_svg, graphviz_available

__all__ = ["build_dot", "dot_to_svg", "graphviz_available"]
