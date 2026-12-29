"""Deterministic Nether Fortresses: crossing bridges, Blaze Spawner towers, Nether Wart courtyards & chest corridors."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from ..interaction_data import interaction_data
from .structure_blocks import StructureBlocks, chunk_population

REGION_CHUNKS = 16  # 256x256 blocks per region
REGION_BLOCKS = REGION_CHUNKS * 16
MARGIN = 40
_BRIDGE_REACH = 26
_FLOOR = 58
_PILLAR_BASE = 28


@dataclass(frozen=True, slots=True)
class FortressInfo:
    center: tuple[int, int, int]
    bbox: tuple[int, int, int, int, int, int]
    blocks: StructureBlocks
    spawns: tuple[tuple[int, int, int, str, str | None], ...]
    chests: tuple[tuple[int, int, int, str], ...]
    spawners: tuple[tuple[int, int, int, str], ...]

    @property
    def fluids(self):
        return frozenset(self.blocks.positions(fluid_only=True))


def _splitmix64(x: int) -> int:
    x = (x + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return x ^ (x >> 31)


@lru_cache(maxsize=1)
def _palette() -> dict[str, int]:
    b = interaction_data().by_name
    return {
        "air": 0,
        "nether_bricks": b["nether_bricks"].default,
        "nether_brick_fence": b["nether_brick_fence"].default,
        "stairs_n": b["nether_brick_stairs"].state(facing="north", half="bottom", shape="straight", waterlogged=False),
        "stairs_e": b["nether_brick_stairs"].state(facing="east", half="bottom", shape="straight", waterlogged=False),
        "stairs_w": b["nether_brick_stairs"].state(facing="west", half="bottom", shape="straight", waterlogged=False),
        "soul_sand": b["soul_sand"].default,
        "nether_wart": b["nether_wart"].state(age=3),
        "lava": b["lava"].default,
        "spawner": b["spawner"].default,
        "chest": b["chest"].state(facing="south", type="single", waterlogged=False),
    }


def _pillar_down(out: dict[tuple[int, int, int], int], x: int, y_top: int, z: int, brick: int, y_bottom: int = _PILLAR_BASE) -> None:
    for wy in range(y_bottom, y_top + 1):
        out[(x, wy, z)] = brick


def _build_bridge_x(
    out: dict[tuple[int, int, int], int], p: dict[str, int], x0: int, x1: int, y: int, cz: int
) -> None:
    brick, fence, air = p["nether_bricks"], p["nether_brick_fence"], p["air"]
    for wx in range(x0, x1 + 1):
        for dz in range(-2, 3):
            out[(wx, y, cz + dz)] = brick
            out[(wx, y - 1, cz + dz)] = brick
            for dy in range(1, 5):
                out[(wx, y + dy, cz + dz)] = air
        out[(wx, y + 1, cz - 2)] = fence
        out[(wx, y + 1, cz + 2)] = fence
        if wx % 8 == 0:
            _pillar_down(out, wx, y - 2, cz - 2, brick)
            _pillar_down(out, wx, y - 2, cz + 2, brick)


def _build_bridge_z(
    out: dict[tuple[int, int, int], int], p: dict[str, int], cx: int, y: int, z0: int, z1: int
) -> None:
    brick, fence, air = p["nether_bricks"], p["nether_brick_fence"], p["air"]
    for wz in range(z0, z1 + 1):
        for dx in range(-2, 3):
            out[(cx + dx, y, wz)] = brick
            out[(cx + dx, y - 1, wz)] = brick
            for dy in range(1, 5):
                out[(cx + dx, y + dy, wz)] = air
        out[(cx - 2, y + 1, wz)] = fence
        out[(cx + 2, y + 1, wz)] = fence
        if wz % 8 == 0:
            _pillar_down(out, cx - 2, y - 2, wz, brick)
            _pillar_down(out, cx + 2, y - 2, wz, brick)


@lru_cache(maxsize=128)
def _layout(seed: int, rx: int, rz: int):
    """Locate a fortress without allocating its block map or population."""
    h_val = _splitmix64(seed ^ (rx * 0x51F3A19B) ^ (rz * 0x29A7C3D1))
    if (rx != 0 or rz != 0) and (h_val % 5) >= 2:
        return None
    if rx == 0 and rz == 0:
        cx = 84 + (h_val & 31)
        cz = 48 + ((h_val >> 8) & 31)
    else:
        span = REGION_BLOCKS - 2 * MARGIN
        cx = rx * REGION_BLOCKS + MARGIN + (h_val % span)
        cz = rz * REGION_BLOCKS + MARGIN + ((h_val >> 20) % span)
    bounds = (cx-_BRIDGE_REACH, _PILLAR_BASE, cz-_BRIDGE_REACH,
              cx+_BRIDGE_REACH, _FLOOR+6, cz+_BRIDGE_REACH)
    return (cx, _FLOOR+1, cz), bounds


@lru_cache(maxsize=32)
def _region_fortress(seed: int, rx: int, rz: int) -> FortressInfo | None:
    layout = _layout(seed, rx, rz)
    if layout is None:
        return None
    center, bounds = layout
    cx, _, cz = center
    y = _FLOOR
    p = _palette()
    brick, fence, air = p["nether_bricks"], p["nether_brick_fence"], p["air"]

    out: dict[tuple[int, int, int], int] = {}
    fluids: set[tuple[int, int, int]] = set()
    spawns: list[tuple[int, int, int, str, str | None]] = []
    chests: list[tuple[int, int, int, str]] = []
    spawners: list[tuple[int, int, int, str]] = []

    # 1. Long crossing bridges + central junction platform (13x13)
    _build_bridge_x(out, p, cx - _BRIDGE_REACH, cx + _BRIDGE_REACH, y, cz)
    _build_bridge_z(out, p, cx, y, cz - _BRIDGE_REACH, cz + _BRIDGE_REACH)
    for dx in range(-4, 5):
        for dz in range(-4, 5):
            out[(cx + dx, y, cz + dz)] = brick
            out[(cx + dx, y - 1, cz + dz)] = brick
            for dy in range(1, 6):
                out[(cx + dx, y + dy, cz + dz)] = air
            if abs(dx) == 4 or abs(dz) == 4:
                if abs(dx) > 1 and abs(dz) > 1:
                    out[(cx + dx, y + 1, cz + dz)] = fence
    for sx_off in (-4, 4):
        for sz_off in (-4, 4):
            _pillar_down(out, cx + sx_off, y - 2, cz + sz_off, brick)

    # 2. Blaze Spawner Tower on East bridge end (cx + 18..26, cz - 4..4)
    bx, bz = cx + 21, cz
    for dx in range(-4, 5):
        for dz in range(-4, 5):
            out[(bx + dx, y, bz + dz)] = brick
            out[(bx + dx, y + 3, bz + dz)] = brick
            for dy in (1, 2, 4, 5, 6):
                out[(bx + dx, y + dy, bz + dz)] = air
            if abs(dx) == 4 or abs(dz) == 4:
                out[(bx + dx, y + 4, bz + dz)] = fence
    # Staircase ascending from y to y+3 along north edge
    for step in range(4):
        for dz in (-1, 0, 1):
            out[(bx - 4 + step, y + 3, bz + dz)] = air
            out[(bx - 4 + step, y + step, bz + dz)] = p["stairs_e"] if step > 0 else brick
            if step > 0:
                out[(bx - 4 + step, y + step - 1, bz + dz)] = brick
    sp_pos = (bx + 1, y + 5, bz)
    out[(bx + 1, y + 4, bz)] = brick
    out[sp_pos] = p["spawner"]
    spawners.append((*sp_pos, "blaze"))
    spawns.append((bx, y + 4, bz - 2, "blaze", None))
    spawns.append((bx + 2, y + 4, bz + 2, "blaze", None))

    # 3. Nether Wart Courtyard on West bridge end (cx - 26 .. cx - 16, cz - 5 .. cz + 5)
    wx0, wz0 = cx - 21, cz
    for dx in range(-5, 6):
        for dz in range(-5, 6):
            out[(wx0 + dx, y, wz0 + dz)] = brick
            for dy in range(1, 7):
                out[(wx0 + dx, y + dy, wz0 + dz)] = air
            if abs(dx) == 5 or abs(dz) == 5:
                if abs(dz) > 1 or dx < 0:
                    for dy in (1, 2, 3, 4):
                        out[(wx0 + dx, y + dy, wz0 + dz)] = brick
            out[(wx0 + dx, y + 5, wz0 + dz)] = brick
    # Twin soul_sand planters topped with mature nether_wart
    for side_z in (-2, 2):
        for dx in range(-2, 3):
            out[(wx0 + dx, y + 1, wz0 + side_z)] = p["soul_sand"]
            out[(wx0 + dx, y + 2, wz0 + side_z)] = p["nether_wart"]
    out[(wx0, y + 1, wz0)] = p["lava"]
    fluids.add((wx0, y + 1, wz0))

    # 4. Covered Treasure Corridor on North bridge end (cx - 3..3, cz - 26..-14)
    nx, nz = cx, cz - 20
    for dx in range(-3, 4):
        for dz in range(-5, 6):
            out[(nx + dx, y, nz + dz)] = brick
            out[(nx + dx, y + 4, nz + dz)] = brick
            for dy in (1, 2, 3):
                out[(nx + dx, y + dy, nz + dz)] = air
            if abs(dx) == 3:
                for dy in (1, 2, 3):
                    out[(nx + dx, y + dy, nz + dz)] = fence if (dy == 2 and dz % 2 == 0) else brick
    chest_a = (nx - 2, y + 1, nz - 2)
    chest_b = (nx + 2, y + 1, nz + 1)
    out[chest_a] = p["chest"]
    out[chest_b] = p["chest"]
    chests.append((*chest_a, "fortress"))
    chests.append((*chest_b, "fortress"))

    # Fortress garrison
    spawns.append((cx - 10, y + 1, cz, "wither_skeleton", None))
    spawns.append((cx + 10, y + 1, cz, "wither_skeleton", None))
    spawns.append((cx, y + 1, cz - 10, "wither_skeleton", None))
    spawns.append((cx, y + 1, cz + 14, "blaze", None))
    spawns.append((cx, y + 1, cz + 18, "skeleton", None))
    spawns.append((cx + 2, y + 1, cz + 2, "magma_cube", None))

    return FortressInfo(
        center=center,
        bbox=bounds,
        blocks=StructureBlocks(out, fluids),
        spawns=tuple(spawns),
        chests=tuple(chests),
        spawners=tuple(spawners),
    )


def _for_chunk(gen, cx: int, cz: int) -> FortressInfo | None:
    if not getattr(gen, "structures", True):
        return None
    rx, rz = cx // REGION_CHUNKS, cz // REGION_CHUNKS
    layout = _layout(gen.seed, rx, rz)
    if layout is None:
        return None
    x0, _, z0, x1, _, z1 = layout[1]
    if not (x0 // 16 <= cx <= x1 // 16 and z0 // 16 <= cz <= z1 // 16):
        return None
    return _region_fortress(gen.seed, rx, rz)


def block_at(gen, x: int, y: int, z: int) -> int | None:
    if not getattr(gen, "structures", True):
        return None
    rx, rz = x // REGION_BLOCKS, z // REGION_BLOCKS
    layout = _layout(gen.seed, rx, rz)
    if layout is None:
        return None
    bx0, by0, bz0, bx1, by1, bz1 = layout[1]
    if not (bx0 <= x <= bx1 and by0 <= y <= by1 and bz0 <= z <= bz1):
        return None
    return _region_fortress(gen.seed, rx, rz).blocks.get((x, y, z))


def decorate_chunk(gen, chunk, cx: int, cz: int) -> None:
    entry = _for_chunk(gen, cx, cz)
    if entry is None:
        return
    entry.blocks.stamp(chunk, cx, cz)


def population_in_chunk(gen, cx: int, cz: int):
    entry = _for_chunk(gen, cx, cz)
    if entry is None:
        return (), (), ()
    return chunk_population((entry,), cx, cz)


def spawns_in_chunk(gen, cx: int, cz: int) -> tuple[tuple[int, int, int, str, str | None], ...]:
    entry = _for_chunk(gen, cx, cz)
    if entry is None or not entry.spawns:
        return ()
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    return tuple(row for row in entry.spawns if x0 <= row[0] <= x1 and z0 <= row[2] <= z1)


def chests_in_chunk(gen, cx: int, cz: int) -> tuple[tuple[int, int, int, str], ...]:
    entry = _for_chunk(gen, cx, cz)
    if entry is None or not entry.chests:
        return ()
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    return tuple(row for row in entry.chests if x0 <= row[0] <= x1 and z0 <= row[2] <= z1)


def spawners_in_chunk(gen, cx: int, cz: int) -> tuple[tuple[int, int, int, str], ...]:
    entry = _for_chunk(gen, cx, cz)
    if entry is None or not entry.spawners:
        return ()
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    return tuple(row for row in entry.spawners if x0 <= row[0] <= x1 and z0 <= row[2] <= z1)


def nearest_fortress(gen, x: int, z: int, *, max_radius_regions: int = 8) -> tuple[int, int, int] | None:
    if not getattr(gen, "structures", True):
        return None
    rx0 = (int(x) // 16) // REGION_CHUNKS
    rz0 = (int(z) // 16) // REGION_CHUNKS
    best = None
    best_d2 = 1 << 60
    for r in range(max_radius_regions + 1):
        for drx in range(-r, r + 1):
            for drz in range(-r, r + 1):
                if r and abs(drx) != r and abs(drz) != r:
                    continue
                layout = _layout(gen.seed, rx0 + drx, rz0 + drz)
                if layout is None:
                    continue
                sx, sy, sz = layout[0]
                d2 = (sx - x) ** 2 + (sz - z) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best = (sx, sy, sz)
        if best is not None and r >= 1:
            break
    return best
