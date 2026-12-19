"""批量评分的曲线复用、供应容量和路线筛选。"""

import json
from types import SimpleNamespace

import pytest

from bingo_grading.cli import grade_table, main
from bingo_grading.plan import Action, ActionSet, Requirement, solve
from bingo_grading.plan.whole import whole_choice, whole_choices
from bingo_grading.sources import actionsets


def _actions():
    return ActionSet("sample", (
        Action("mine", "minecraft:a", 1.0, {"minecraft:a": 1}, capacity=1.0),
        Action("make", "minecraft:b", 2.0, {"minecraft:b": 1},
               requires=(Requirement("minecraft:a"),)),
        Action("standalone", "minecraft:c", 5.0, {"minecraft:c": 1}),
    ))


@pytest.fixture
def disk(tmp_path, monkeypatch):
    path = tmp_path / "actions.jsonl"
    monkeypatch.setattr(actionsets, "digest_inputs", lambda **kw: "ok")
    actionsets.write(
        path, _actions(), pack="test", budget=3, sources={"minecraft:a": 1, "minecraft:b": 1},
        uncovered={}, stats_digest="ok",
    )
    return path


def test_short_list_and_single_report_insufficient_capacity(disk):
    graph = actionsets.read(disk)
    args = SimpleNamespace(count=2)
    items = ["minecraft:a", "minecraft:c", "minecraft:unknown"]
    rows = grade_table._grade_solved(graph, items, args)
    assert rows == [grade_table._grade_one(graph, name, args) for name in items]
    assert rows[0].whole_cost_tu is None and rows[0].score is None
    assert rows[1].whole_cost_tu == 10.0
    assert "没有这件物品" in rows[2].route_label


def test_two_items_solve_shared_closure_once(disk, monkeypatch):
    graph = actionsets.read(disk)
    sizes = []

    def trace(aset, *args, **kw):
        sizes.append(len(aset.actions))
        return solve(aset, *args, **kw)

    monkeypatch.setattr(grade_table, "solve_plan", trace)
    rows = grade_table._grade_solved(
        graph, ["minecraft:b", "minecraft:a"], SimpleNamespace(count=1.0)
    )
    assert sizes == [2]
    assert [r.whole_cost_tu for r in rows] == [3.0, 1.0]


def test_plan_and_grade_from_disk_do_not_load_snapshot(disk, tmp_path, monkeypatch):
    from bingo_grading.case.context import CaseContext

    monkeypatch.setattr(CaseContext, "load", lambda *a, **kw: pytest.fail("加载了统计快照"))
    out = tmp_path / "plan.json"
    args = ["--actions", str(disk), "--pack-version", "test", "--item", "minecraft:b"]
    assert main(["plan", *args, "--out", str(out)]) == 0
    plan = json.loads(out.read_bytes())
    assert plan["whole_cost_tu"] == 3.0
    assert "落盘" in plan["assumptions"][0]
    assert main(["grade", *args]) == 0
    monkeypatch.setattr(actionsets, "digest_inputs", lambda **kw: "new")
    assert main(["plan", *args]) == 1


@pytest.mark.parametrize("selection", [["--all"], ["--item", "c"], ["--item", "c,b"]])
def test_rebuild_shares_curves_even_for_different_count(disk, tmp_path, monkeypatch, selection):
    calls = []
    built = SimpleNamespace(
        actionset=_actions, uncovered={}, no_action_items=[], missing_prereqs={}
    )
    monkeypatch.setattr(grade_table, "_load_context", lambda args: None)
    monkeypatch.setattr(
        grade_table, "_build_whole_graph",
        lambda *a: (built, ["minecraft:c"], {"minecraft:c": 1}),
    )

    def trace(*args, **kw):
        calls.append(1)
        return solve(*args, **kw)

    monkeypatch.setattr(grade_table, "solve_plan", trace)
    out = tmp_path / "rows.json"
    assert main(["grade", *selection, "--rebuild", "--pack-version", "test",
                 "--actions", str(disk), "--count", "3", "--out", str(out)]) == 0
    assert any(row["whole_cost_tu"] == 15.0 for row in json.loads(out.read_bytes())["items"])
    assert len(calls) == 1


def test_together_builds_and_solves_only_once(tmp_path, monkeypatch):
    built = []
    solved = []

    def build(ctx, first, *, extra_targets, **kw):
        built.append([first, *extra_targets])
        return SimpleNamespace(actionset=_actions)

    def trace(*args, **kw):
        solved.append(1)
        return solve(*args, **kw)

    monkeypatch.setattr(grade_table.source_actions, "build", build)
    monkeypatch.setattr(grade_table, "solve_plan", trace)
    out = tmp_path / "together.json"
    items = ["minecraft:b", "minecraft:c"]
    args = SimpleNamespace(index=None, pack_version="test", count=1, out=str(out), table=False)
    assert grade_table._grade_together(None, items, args) == 0
    assert built == [items] and len(solved) == 1
    assert json.loads(out.read_bytes())["together"]["separate_tu"] == 8.0


def test_ranked_sources_match_successive_exclusions():
    aset = ActionSet("rank", (
        Action("cheap", "x", 4.0, {"x": 1.0}),
        Action("same", "x", 4.0, {"x": 1.0}),
        Action("share", "x", 1.0, {"x": 1.0}, requires=(Requirement("a"), Requirement("b"))),
        Action("get_a", "a", 1.0, {"a": 1.0}, requires=(Requirement("site"),)),
        Action("get_b", "b", 1.0, {"b": 1.0}, requires=(Requirement("site"),)),
        Action("trip", "site", 0.75, {"site": 1.0}, yield_cv=0.1),
    ))
    curves = solve(aset, "x", prune_dominated=False).curves
    ranked = whole_choices(aset, curves, "x", 1, limit=10)
    assert len(ranked) == 3
    seen = set()
    for row in ranked:
        assert row == whole_choice(aset, curves, "x", 1, want_children=True, exclude=frozenset(seen))
        seen.add(row.action_id)
    assert ranked[0].action_id == "share"


@pytest.mark.parametrize("limit", [0, 1, 2, 4])
def test_branch_limit_matches_exhaustive_with_cycles_ties_and_shared_costs(limit):
    from bingo_grading.plan import MODE_PER_USE
    from bingo_grading.plan.whole import branch_choices, dedupe_once_costs

    aset = ActionSet("branch", (
        Action("direct", "x", 3.0, {"x": 1}),
        Action("equal", "x", 3.0, {"x": 1}),
        Action("share", "x", 0.5, {"x": 1},
               requires=(Requirement("a"), Requirement("b"))),
        Action("a", "a", 0.5, {"a": 1}, requires=(Requirement("trip"),)),
        Action("b", "b", 0.5, {"b": 1}, requires=(Requirement("trip"),)),
        Action("trip", "trip", 1.25, {"trip": 1}),
        Action("blocked", "x", 10.0, {"x": 1}, requires=(Requirement("parent"),)),
        Action("parent", "parent", 1.0, {"parent": 1}),
        Action("cycle", "x", 20.0, {"x": 1},
               requires=(Requirement("y", mode=MODE_PER_USE),)),
        Action("y", "y", 1.0, {"y": 1}, requires=(Requirement("x"),)),
        Action("costly", "x", 50.0, {"x": 1}),
    ))
    curves = solve(aset, "x", prune_dominated=False).curves
    ids = ["equal", "direct", "share", "blocked", "cycle", "costly"]
    seen = frozenset({"parent"})
    exhaustive = [
        whole_choice(aset, curves, "x", 1, seen=seen, want_children=True,
                     exclude=frozenset(ids) - {aid})
        for aid in ids
    ]
    feasible = sorted([row for row in exhaustive if row.feasible], key=lambda r: r.cost)
    assert [row.action_id for row in feasible] == ["share", "equal", "direct", "costly"]
    ranked, blocked = branch_choices(
        aset, curves, "x", 1, seen=seen, actions_by_id={a.action_id: a for a in aset.actions},
        action_ids=ids, limit=limit,
    )
    assert blocked == ["blocked", "cycle"]
    assert [(c, dedupe_once_costs(row)) for c, row in ranked] == [
        (row.cost, row) for row in feasible[:limit or None]
    ]


def test_branch_bound_does_not_price_expensive_independent_inputs(monkeypatch):
    from bingo_grading.plan.whole import _Search, branch_choices

    aset = ActionSet("branch", (
        Action("cheap", "x", 1.0, {"x": 1}),
        Action("dear", "x", 10.0, {"x": 1}, requires=(Requirement("extra"),)),
        Action("get", "extra", 1.0, {"extra": 1}),
    ))
    curves = solve(aset, "x", prune_dominated=False).curves
    price = _Search.price
    calls = []

    def trace(self, state):
        calls.append(state[0])
        return price(self, state)

    monkeypatch.setattr(_Search, "price", trace)
    ranked, blocked = branch_choices(
        aset, curves, "x", 1, seen=frozenset(), actions_by_id={a.action_id: a for a in aset.actions},
        action_ids=["cheap", "dear"], limit=1,
    )
    assert [row.action_id for _, row in ranked] == ["cheap"] and not blocked
    assert "extra" not in calls
