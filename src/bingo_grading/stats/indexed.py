"""只读统计索引。原始快照仍是唯一数据源，首次建立时逐行校验。

文件由源文件指纹、内容校验和、目录长度、JSON 目录、逐行 UTF-8 数据组成。
目录记每行的类别、主体和字节数，按偏移按需解码。无可执行对象反序列化。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import model, store
from .model import WorldStat, WorldStatStore


def _fingerprint(path: Path) -> bytes:
    root = store._root(path)
    digest = hashlib.sha256()
    for file in (
        Path(__file__), Path(model.__file__), Path(store.__file__),
        root / store.META_NAME, root / store.SPATIAL_GZ_NAME,
        root / store.SPATIAL_NAME, root / store.FACT_NAME,
    ):
        digest.update(file.name.encode() + b"\0")
        if file.is_file():
            with file.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
        else:
            digest.update(b"<missing>")
    return digest.digest()


def _encode(data: WorldStatStore) -> bytes:
    rows = []
    body = bytearray()
    for row in data.rows.values():
        raw = json.dumps(row.as_dict(), ensure_ascii=False, separators=(",", ":")).encode()
        rows.append((row.stat_type, row.subject, len(raw)))
        body.extend(raw)
    # 群系特异性需要全图密度，但不需要各纵段的大字段。
    samples = {}
    for kind in ("block_density", "ore_density"):
        samples[kind] = {
            dim: list(data.biome_samples(kind, dim))
            for dim in {r.dimension for r in data.of_type(kind)}
        }
    header = json.dumps([sorted(data.pack_versions()), rows, samples], ensure_ascii=False).encode()
    return len(header).to_bytes(8, "big") + header + body


class IndexedStats:
    """仅供建图查询使用，不参与导入、修改和快照导出。"""

    def __init__(self, body: memoryview):
        start = 8 + int.from_bytes(body[:8], "big")
        self._versions, rows, self._samples = json.loads(bytes(body[8:start]))
        self._data = body
        self._types = {}
        self._subjects = {}
        self._decoded = {}
        self._lists = {}
        for kind, subject, size in rows:
            span = (start, start + size)
            self._types.setdefault(kind, []).append(span)
            self._subjects.setdefault((kind, subject), []).append(span)
            start += size
        if start != len(body):
            raise ValueError("统计索引长度错误")

    def _row(self, span: tuple[int, int]) -> WorldStat:
        start, end = span
        if start not in self._decoded:
            self._decoded[start] = WorldStat.from_dict(json.loads(bytes(self._data[start:end])))
        return self._decoded[start]

    def of(self, stat_type: str, subject: str) -> list[WorldStat]:
        key = (stat_type, subject)
        if key not in self._lists:
            self._lists[key] = [self._row(s) for s in self._subjects.get(key, ())]
        return self._lists[key]

    def iter_type(self, stat_type: str):
        for span in self._types.get(stat_type, ()):
            yield self._row(span)

    def of_type(self, stat_type: str) -> list[WorldStat]:
        if stat_type not in self._lists:
            self._lists[stat_type] = list(self.iter_type(stat_type))
        return self._lists[stat_type]

    def densities_for(self, subject: str):
        spans = self._subjects.get(("block_density", subject), []) + self._subjects.get(
            ("ore_density", subject), []
        )
        return [self._row(s) for s in sorted(spans)]

    def biome_samples(self, kind: str, dimension: str):
        return self._samples[kind].get(dimension, ())

    def pack_versions(self) -> set[str]:
        return set(self._versions)


def load(path: Path, index: Path) -> WorldStatStore | IndexedStats:
    """按内容命中。损坏、快照变动或目录只读时回退到正常加载。"""
    try:
        key = _fingerprint(path)
    except OSError:
        return store.load(path)
    try:
        raw = memoryview(index.read_bytes())
        body = raw[64:]
        if raw[:32] == key and raw[32:64] == hashlib.sha256(body).digest():
            return IndexedStats(body)
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    data = store.load(path)
    try:
        body = _encode(data)
        if key != _fingerprint(path):
            return data
        index.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=index.parent) as directory:
            temp = Path(directory) / "stats"
            with temp.open("wb") as out:
                out.write(key + hashlib.sha256(body).digest())
                out.write(body)
            temp.replace(index)
    except OSError:
        pass
    return data
