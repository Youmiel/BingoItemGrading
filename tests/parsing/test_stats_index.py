"""索引只加速快照读取，不能改变行顺序、元数据或输入校验。"""

import pytest

from bingo_grading.stats import indexed, store
from bingo_grading.stats.model import StatError, WorldStat, WorldStatStore


def _write(path, blocks=10):
    data = WorldStatStore()
    for kind, subject in [("ore_density", "a"), ("block_density", "b"), ("block_density", "a")]:
        data.add(WorldStat(
            pack_version="test", scope_level="biome", dimension="world", biome="plain",
            stat_type=kind, subject=subject, condition="",
            value={"total_blocks": blocks, "per_chunk_density": 1.0, "equivalent_chunks": 10},
            sample_size=100, confidence="medium", note="说明", provenance="fixture",
        ))
    store.dump(data, path)


def test_index_queries_are_lazy_and_preserve_source_order(tmp_path):
    _write(tmp_path)
    index = tmp_path / "stats.bgidx"
    first = indexed.load(tmp_path, index)
    warm = indexed.load(tmp_path, index)
    assert isinstance(warm, indexed.IndexedStats)
    assert not warm._decoded
    assert warm.pack_versions() == first.pack_versions()
    assert warm.of("ore_density", "a") == first.of("ore_density", "a")
    assert len(warm._decoded) == 1
    assert list(map(tuple, warm.biome_samples("block_density", "world"))) == list(
        first.biome_samples("block_density", "world")
    )
    assert len(warm._decoded) == 1
    assert warm.densities_for("a") == first.densities_for("a")
    assert warm.of_type("block_density") == first.of_type("block_density")


def test_invalidated_index_and_corruption(tmp_path):
    _write(tmp_path)
    index = tmp_path / "stats.bgidx"
    indexed.load(tmp_path, index)
    _write(tmp_path, 15)
    assert indexed.load(tmp_path, index).of("block_density", "a")[0].value["total_blocks"] == 15
    index.write_bytes(index.read_bytes()[:-1])
    assert indexed.load(tmp_path, index).of("block_density", "a")[0].value["total_blocks"] == 15
    assert isinstance(indexed.load(tmp_path, index), indexed.IndexedStats)
    (tmp_path / store.META_NAME).write_text('{"layout_version":-1}', encoding="utf-8")
    with pytest.raises(StatError):
        indexed.load(tmp_path, index)
