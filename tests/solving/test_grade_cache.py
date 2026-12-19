"""全库价格缓存的复用、失效与重建。"""

import argparse
import json

import pytest

from bingo_grading import grade
from bingo_grading.cli import grade_cache, grade_table
from bingo_grading.plan import Action, ActionSet, Requirement
from bingo_grading.sources import actionsets


@pytest.fixture
def grading(tmp_path, monkeypatch):
    path = tmp_path / "actions.jsonl"
    out = tmp_path / "out.json"
    args = argparse.Namespace(
        actions=str(path), index=str(tmp_path / "index"), pack_version="test",
        stats=str(tmp_path), cache_grades=True, count=1.0, out=str(out), table=False,
    )
    monkeypatch.setattr(actionsets, "digest_inputs", lambda **kw: "ok")
    calls = []
    original = grade.best_whole_cost

    def observe(aset, curves, name, *args, **kwargs):
        calls.append(name)
        return original(aset, curves, name, *args, **kwargs)

    monkeypatch.setattr(grade, "best_whole_cost", observe)

    def run(cost=1.0, *, gaps=0, digest="ok"):
        calls.clear()
        aset = ActionSet("test", (
            Action("get", "a", cost, {"a": 1}),
            Action("make", "b", 2.0, {"b": 1}, requires=(Requirement("a"),)),
            Action("end", "c", 1.0, {"c": 1}, requires=(Requirement("b"),)),
            Action("other", "d", 1.0, {"d": 1}),
        ))
        actionsets.write(
            path, aset, pack="test", budget=4, sources=dict.fromkeys("abcd", 1),
            uncovered={"gap:b": gaps}, stats_digest=digest,
        )
        status = grade_table._grade_all(args)
        return json.loads(out.read_bytes()) if status == 0 else None

    return args, run, calls, path.with_name("actions.jsonl.grades.json")


def test_cached_and_clean_prices_match_after_graph_edit(grading):
    args, run, calls, cache = grading
    first = run()
    assert calls == list("abcd") and cache.exists()
    assert run() == first and not calls
    updated = run(5)
    assert calls == list("abc")
    assert updated["items"][2]["whole_cost_tu"] == 8
    args.cache_grades = False
    assert run(5) == updated and calls == list("abcd")


def test_cached_prices_still_read_metadata_and_reject_stale_input(grading):
    args, run, calls, cache = grading
    run()
    updated = run(gaps=3)
    assert not calls
    assert updated["items"][1]["uncovered_own"] == 3
    assert updated["items"][2]["uncovered_total"] == 3
    assert run(digest="stale") is None


def test_count_policy_rebuild_and_corruption_invalidate_cache(grading, monkeypatch):
    args, run, calls, cache = grading
    run()
    args.count = 2.0
    expected = run()
    assert calls == list("abcd")
    for corrupt in (b"{", cache.read_bytes().replace(b'"get"', b'"bad"')):
        cache.write_bytes(corrupt)
        assert run() == expected and calls == list("abcd")
    monkeypatch.setattr(grade_cache, "_policy", lambda count: "changed")
    assert run() == expected and calls == list("abcd")
    graph = actionsets.read(args.actions)
    reset = grade_cache.GradeCache.open(
        cache.parent / "actions.jsonl", graph.actionset, graph.targets, args.count, rebuild=True
    )
    assert not reset.hit and not reset.prices


def test_propagate_removal_through_cycles_and_byproducts():
    aset = ActionSet("ring", (
        Action("a", "a", 2, {"a": 1, "side": 1}, requires=(Requirement("b"),)),
        Action("b", "b", 1, {"b": 1}, requires=(Requirement("a"), Requirement("gone"))),
    ))
    assert grade_cache._affected(aset, {"gone": "v1"}, {}) == {"a", "b", "side", "gone"}
