"""Chunk-local structure templates. Only the builder needs a coordinate dict."""
from array import array
from bisect import bisect_left
from collections.abc import Mapping


def chunk_population(entries, cx, cz):
    """Filter all three population tables after a single structure lookup."""
    if not entries:
        return (), (), ()
    chests, spawners, spawns = [], [], []
    for entry in entries:
        for rows, out in ((entry.chests, chests), (entry.spawners, spawners), (entry.spawns, spawns)):
            for row in rows:
                if row[0] // 16 == cx and row[2] // 16 == cz:
                    out.append(row)
    return tuple(chests), tuple(spawners), tuple(spawns)


class StructureBlocks(Mapping):
    """Immutable after construction. Preserve write order within each palette."""
    __slots__ = ("_chunks", "_count")

    def __init__(self, blocks, fluids):
        self._count = len(blocks)
        chunks = self._chunks = {}
        for pos, state in blocks.items():
            x, y, z = pos
            key = (x >> 4, z >> 4)
            sections = chunks.get(key)
            if sections is None:
                sections = chunks[key] = {}
            sy = y >> 4
            rows = sections.get(sy)
            if rows is None:
                rows = sections[sy] = []
            # 12-bit local index, 15-bit block state, 1-bit fluid flag.
            index = ((y & 15) << 8) | ((z & 15) << 4) | (x & 15)
            rows.append((index << 16) | (state << 1) | (pos in fluids))

        for sections in chunks.values():
            for sy, rows in sections.items():
                # Binary search for sparse reads. The inverse permutation lets
                # chunk encoding retain the original palette insertion order.
                order = array("H", [0]) * len(rows)
                packed = array("I", [0]) * len(rows)
                for rank, original in enumerate(sorted(range(len(rows)), key=rows.__getitem__)):
                    order[original] = rank
                    packed[rank] = rows[original]
                sections[sy] = (packed, order)

    def __len__(self):
        return self._count

    def __getitem__(self, pos):
        x, y, z = pos
        sections = self._chunks.get((x >> 4, z >> 4))
        pair = sections.get(y >> 4) if sections else None
        if pair:
            rows = pair[0]
            index = ((y & 15) << 8) | ((z & 15) << 4) | (x & 15)
            i = bisect_left(rows, index << 16)
            if i < len(rows) and rows[i] >> 16 == index:
                return (rows[i] & 65535) >> 1
        raise KeyError(pos)

    def positions(self, *, fluid_only=False):
        for (cx, cz), sections in self._chunks.items():
            for sy, (rows, order) in sections.items():
                for i in order:
                    word = rows[i]
                    if not fluid_only or word & 1:
                        yield ((cx << 4) + ((word >> 16) & 15),
                               (sy << 4) + (word >> 24),
                               (cz << 4) + ((word >> 20) & 15))

    def __iter__(self):
        return self.positions()

    def stamp(self, chunk, cx, cz):
        sections = self._chunks.get((cx, cz))
        if not sections:
            return
        low = chunk.min_y + 1
        high = chunk.min_y + chunk.height
        for sy, (rows, order) in sections.items():
            base = sy << 4
            for i in order:
                word = rows[i]
                y = base + (word >> 24)
                if low <= y < high:
                    chunk.set_block((word >> 16) & 15, y, (word >> 20) & 15,
                                    (word & 65535) >> 1, fluid=bool(word & 1))
