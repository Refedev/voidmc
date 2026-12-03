"""Deterministic region-based natural Overworld structures (wells, houses, watchtowers, ruined portals)."""
from __future__ import annotations

from functools import lru_cache

from ..interaction_data import interaction_data

REGION_CHUNKS = 12  # 192x192 blocks per region
REGION_BLOCKS = REGION_CHUNKS * 16
MARGIN = 12

# Biome indices matching landscape.py
_PLAIN, _FOREST, _DESERT, _TAIGA, _SNOW = 0, 1, 2, 3, 4
_BIRCH, _SAVANNA = 9, 10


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
        "sandstone": b["sandstone"].default,
        "sandstone_slab": b["sandstone_slab"].state(type="bottom", waterlogged=False),
        "water": b["water"].default,
        "cobblestone": b["cobblestone"].default,
        "mossy_cobblestone": b["mossy_cobblestone"].default,
        "oak_planks": b["oak_planks"].default,
        "oak_log": b["oak_log"].state(axis="y"),
        "oak_slab_top": b["oak_slab"].state(type="top", waterlogged=False),
        "oak_slab_bot": b["oak_slab"].state(type="bottom", waterlogged=False),
        "glass_pane": b["glass_pane"].default,
        "oak_door_low": b["oak_door"].state(facing="north", half="lower", hinge="left", open=False, powered=False),
        "oak_door_high": b["oak_door"].state(facing="north", half="upper", hinge="left", open=False, powered=False),
        "torch": b["torch"].default,
        "crafting_table": b["crafting_table"].default,
        "barrel": b["barrel"].state(facing="up", open=False),
        "oak_fence": b["oak_fence"].default,
        "lantern": b["lantern"].state(hanging=False, waterlogged=False),
        "netherrack": b["netherrack"].default,
        "magma_block": b["magma_block"].default,
        "obsidian": b["obsidian"].default,
        "crying_obsidian": b["crying_obsidian"].default,
        "gold_block": b["gold_block"].default,
    }


def _build_desert_well(ox: int, oy: int, oz: int, p: dict[str, int], out: dict[tuple[int, int, int], int]) -> None:
    ss = p["sandstone"]
    slab = p["sandstone_slab"]
    wat = p["water"]
    # 5x5 base platform at oy-1..oy, sunken cross water, 4 pillars + roof
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy - 1, oz + dz)] = ss
            out[(ox + dx, oy, oz + dz)] = ss
            for dy in range(1, 5):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dx, dz in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
        out[(ox + dx, oy, oz + dz)] = wat
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        out[(ox + dx, oy + 1, oz + dz)] = slab
    for dx in (-1, 1):
        for dz in (-1, 1):
            out[(ox + dx, oy + 2, oz + dz)] = ss
            out[(ox + dx, oy + 3, oz + dz)] = ss
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            out[(ox + dx, oy + 4, oz + dz)] = slab
    out[(ox, oy + 4, oz)] = ss


def _build_village_house(ox: int, oy: int, oz: int, p: dict[str, int], out: dict[tuple[int, int, int], int]) -> None:
    # 7x6x7 house (dx, dz in -3..3)
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            out[(ox + dx, oy - 1, oz + dz)] = p["cobblestone"]
            out[(ox + dx, oy, oz + dz)] = p["cobblestone"]
            for dy in range(1, 6):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dy in range(1, 4):
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                if abs(dx) == 2 or abs(dz) == 2:
                    if abs(dx) == 2 and abs(dz) == 2:
                        out[(ox + dx, oy + dy, oz + dz)] = p["oak_log"]
                    else:
                        out[(ox + dx, oy + dy, oz + dz)] = p["oak_planks"]
    # Windows + door (north = dz=-2)
    out[(ox, oy + 1, oz - 2)] = p["oak_door_low"]
    out[(ox, oy + 2, oz - 2)] = p["oak_door_high"]
    out[(ox, oy + 2, oz + 2)] = p["glass_pane"]
    out[(ox - 2, oy + 2, oz)] = p["glass_pane"]
    out[(ox + 2, oy + 2, oz)] = p["glass_pane"]
    # Roof
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            out[(ox + dx, oy + 4, oz + dz)] = p["oak_planks"] if max(abs(dx), abs(dz)) <= 2 else p["oak_slab_top"]
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            out[(ox + dx, oy + 5, oz + dz)] = p["oak_slab_bot"]
    # Interior furnishing
    out[(ox - 1, oy + 1, oz + 1)] = p["crafting_table"]
    out[(ox + 1, oy + 1, oz + 1)] = p["barrel"]
    out[(ox, oy + 3, oz)] = p["torch"]


def _build_watchtower(ox: int, oy: int, oz: int, p: dict[str, int], out: dict[tuple[int, int, int], int]) -> None:
    # 5x9x5 timber & mossy cobblestone watchtower
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy - 1, oz + dz)] = p["mossy_cobblestone"]
            out[(ox + dx, oy, oz + dz)] = p["mossy_cobblestone"] if max(abs(dx), abs(dz)) <= 2 else p["cobblestone"]
            for dy in range(1, 9):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dx in (-2, 2):
        for dz in (-2, 2):
            for dy in range(1, 8):
                out[(ox + dx, oy + dy, oz + dz)] = p["oak_log"] if dy > 2 else p["mossy_cobblestone"]
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy + 5, oz + dz)] = p["oak_planks"]
            if abs(dx) == 2 or abs(dz) == 2:
                out[(ox + dx, oy + 6, oz + dz)] = p["oak_fence"]
            out[(ox + dx, oy + 8, oz + dz)] = p["oak_slab_bot"]
    out[(ox, oy + 6, oz)] = p["lantern"]


def _build_ruined_portal(ox: int, oy: int, oz: int, p: dict[str, int], out: dict[tuple[int, int, int], int]) -> None:
    # 5x6x5 netherrack/magma scatter + partial obsidian frame + gold block
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy, oz + dz)] = p["magma_block"] if (dx + dz) % 5 == 0 else p["netherrack"]
            for dy in range(1, 6):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dx in (-1, 0, 1, 2):
        out[(ox + dx, oy, oz)] = p["obsidian"]
    for dy in range(1, 5):
        out[(ox - 1, oy + dy, oz)] = p["crying_obsidian"] if dy == 3 else p["obsidian"]
    for dy in range(1, 4):
        out[(ox + 2, oy + dy, oz)] = p["obsidian"]
    out[(ox - 1, oy + 5, oz)] = p["obsidian"]
    out[(ox, oy + 5, oz)] = p["crying_obsidian"]
    out[(ox + 1, oy + 1, oz + 1)] = p["gold_block"]


@lru_cache(maxsize=64)
def _region_structure(seed: int, sea_level: int, caves: bool, rx: int, rz: int, gen_fn):
    """Return (bbox, blocks_dict) or None for a 12x12 chunk region."""
    if rx == 0 and rz == 0:
        return None
    h_val = _splitmix64(seed ^ (rx * 341873128712) ^ (rz * 132897987541))
    # Spawn inside [REGION_BLOCKS * r + MARGIN, REGION_BLOCKS * (r + 1) - MARGIN)
    span = REGION_BLOCKS - 2 * MARGIN
    sx = rx * REGION_BLOCKS + MARGIN + (h_val % span)
    sz = rz * REGION_BLOCKS + MARGIN + ((h_val >> 20) % span)
    h, kind = gen_fn(sx, sz)
    if h <= sea_level + 1:
        return None
    corners = [gen_fn(sx + dx, sz + dz)[0] for dx in (-3, 3) for dz in (-3, 3)]
    if max(corners) - min(corners) > 2 or min(corners) <= sea_level:
        return None

    p = _palette()
    out: dict[tuple[int, int, int], int] = {}
    ruined_roll = (h_val >> 40) & 3
    if ruined_roll == 0 or kind == _SNOW:
        _build_ruined_portal(sx, h, sz, p, out)
    elif kind == _DESERT:
        _build_desert_well(sx, h, sz, p, out)
    elif kind in (_PLAIN, _SAVANNA):
        _build_village_house(sx, h, sz, p, out)
    elif kind in (_FOREST, _BIRCH, _TAIGA):
        _build_watchtower(sx, h, sz, p, out)
    else:
        return None

    xs = [k[0] for k in out]
    ys = [k[1] for k in out]
    zs = [k[2] for k in out]
    bbox = (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))
    return bbox, out


def _get(gen, rx: int, rz: int):
    return _region_structure(gen.seed, gen.sea_level, bool(gen.caves), rx, rz, gen._column)


def block_at(gen, x: int, y: int, z: int) -> int | None:
    """Return exact structure block state (or None if outside any structure)."""
    rx = (x // 16) // REGION_CHUNKS
    rz = (z // 16) // REGION_CHUNKS
    entry = _get(gen, rx, rz)
    if entry is None:
        return None
    bbox, blocks = entry
    if not (bbox[0] <= x <= bbox[3] and bbox[1] <= y <= bbox[4] and bbox[2] <= z <= bbox[5]):
        return None
    return blocks.get((x, y, z))


def decorate_chunk(gen, chunk, cx: int, cz: int) -> None:
    """Stamp any deterministic structure intersecting chunk (cx, cz)."""
    rx = cx // REGION_CHUNKS
    rz = cz // REGION_CHUNKS
    entry = _get(gen, rx, rz)
    if entry is None:
        return
    bbox, blocks = entry
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    if bbox[3] < x0 or bbox[0] > x1 or bbox[5] < z0 or bbox[2] > z1:
        return
    low, high = chunk.min_y + 1, chunk.min_y + chunk.height - 1
    for (wx, wy, wz), state in blocks.items():
        if x0 <= wx <= x1 and z0 <= wz <= z1 and low <= wy <= high:
            chunk.set_block(wx - x0, wy, wz - z0, state)
