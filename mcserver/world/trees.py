"""Tree, fungus, huge mushroom & azalea canopy generation matching Vanilla Java 26.1."""
from __future__ import annotations

from functools import lru_cache

from ..interaction_data import interaction_data
from .blocks import AIR_STATES


SAPLING_TO_SPECIES = {
    "oak_sapling": "oak",
    "spruce_sapling": "spruce",
    "birch_sapling": "birch",
    "jungle_sapling": "jungle",
    "acacia_sapling": "acacia",
    "dark_oak_sapling": "dark_oak",
    "cherry_sapling": "cherry",
    "pale_oak_sapling": "pale_oak",
    "mangrove_propagule": "mangrove",
    "azalea": "azalea",
    "flowering_azalea": "azalea",
    "red_mushroom": "red_mushroom",
    "brown_mushroom": "brown_mushroom",
    "crimson_fungus": "crimson",
    "warped_fungus": "warped",
}

SAPLING_BLOCKS = frozenset(SAPLING_TO_SPECIES)

_LOGS = {
    "oak": ("oak_log", "oak_leaves"),
    "spruce": ("spruce_log", "spruce_leaves"),
    "birch": ("birch_log", "birch_leaves"),
    "jungle": ("jungle_log", "jungle_leaves"),
    "acacia": ("acacia_log", "acacia_leaves"),
    "dark_oak": ("dark_oak_log", "dark_oak_leaves"),
    "cherry": ("cherry_log", "cherry_leaves"),
    "pale_oak": ("pale_oak_log", "pale_oak_leaves"),
    "mangrove": ("mangrove_log", "mangrove_leaves"),
    "azalea": ("oak_log", "azalea_leaves"),
    "red_mushroom": ("mushroom_stem", "red_mushroom_block"),
    "brown_mushroom": ("mushroom_stem", "brown_mushroom_block"),
    "crimson": ("crimson_stem", "nether_wart_block"),
    "warped": ("warped_stem", "warped_wart_block"),
}


@lru_cache(maxsize=1)
def _tree_palette() -> dict[str, int]:
    b = interaction_data().by_name
    out: dict[str, int] = {}
    for species, (log_name, leaf_name) in _LOGS.items():
        log_bt = b[log_name]
        leaf_bt = b[leaf_name]
        out[f"{species}:log"] = log_bt.state(axis="y") if log_bt.has("axis") else log_bt.default
        if leaf_bt.has("persistent") and leaf_bt.has("distance"):
            out[f"{species}:leaf"] = leaf_bt.state(distance=1, persistent=False, waterlogged=False) if leaf_bt.has("waterlogged") else leaf_bt.state(distance=1, persistent=False)
        else:
            out[f"{species}:leaf"] = leaf_bt.default
    out["flowering_azalea_leaves"] = b["flowering_azalea_leaves"].state(distance=1, persistent=False, waterlogged=False)
    out["shroomlight"] = b["shroomlight"].default
    out["dirt"] = b["dirt"].default
    return out


def _replaceable(idata, state: int) -> bool:
    if state in AIR_STATES:
        return True
    bname = idata.block(state).name
    return (
        bname in SAPLING_BLOCKS
        or bname.endswith("_leaves")
        or bname in ("short_grass", "tall_grass", "fern", "snow", "vine", "moss_carpet")
    )


def _find_2x2(read_fn, pos: tuple[int, int, int], block_name: str, idata) -> tuple[int, int] | None:
    x, y, z = pos
    for ox in (-1, 0):
        for oz in (-1, 0):
            if all(idata.block(read_fn((x + ox + dx, y, z + oz + dz))).name == block_name for dx in (0, 1) for dz in (0, 1)):
                return (x + ox, z + oz)
    return None


def grow_tree_changes(
    read_fn,
    pos: tuple[int, int, int],
    block_name: str,
    rng,
    *,
    min_y: int = -64,
    max_y: int = 319,
    max_changes: int | None = None,
) -> dict[tuple[int, int, int], int] | None:
    """Compute `{world_pos: new_state}` for growing a sapling/fungus/mushroom into a tree, or None if blocked."""
    species = SAPLING_TO_SPECIES.get(block_name)
    if species is None:
        return None
    idata = interaction_data()
    pal = _tree_palette()
    log_state = pal[f"{species}:log"]
    leaf_state = pal[f"{species}:leaf"]
    x, y, z = pos

    mega_origin = None
    if species in ("dark_oak", "pale_oak"):
        mega_origin = _find_2x2(read_fn, pos, block_name, idata)
        if mega_origin is None:
            return None
    elif species in ("spruce", "jungle"):
        mega_origin = _find_2x2(read_fn, pos, block_name, idata)

    # Trunk height and clearance
    if species in ("red_mushroom", "brown_mushroom"):
        height = rng.randint(4, 6)
    elif species in ("crimson", "warped"):
        height = rng.randint(5, 8)
    elif mega_origin is not None:
        height = rng.randint(6, 9)
    else:
        height = rng.randint(4, 6)

    if y < min_y + 1 or y + height + 2 > max_y:
        return None

    trunks: list[tuple[int, int, int]] = []
    leaves: list[tuple[int, int, int]] = []
    extras: dict[tuple[int, int, int], int] = {}

    if mega_origin is not None:
        mx, mz = mega_origin
        for dy in range(height):
            for dx in (0, 1):
                for dz in (0, 1):
                    p = (mx + dx, y + dy, mz + dz)
                    if dy > 0 and not _replaceable(idata, read_fn(p)):
                        return None
                    trunks.append(p)
        top_y = y + height - 1
        for dy, r in ((-2, 2), (-1, 2), (0, 2), (1, 1)):
            cy = top_y + dy
            for dx in range(-r, r + 2):
                for dz in range(-r, r + 2):
                    if abs(dx - 0.5) + abs(dz - 0.5) <= r + 1.1:
                        leaves.append((mx + dx, cy, mz + dz))
    elif species == "acacia":
        bend_dx, bend_dz = ((1, 0), (-1, 0), (0, 1), (0, -1))[rng.randrange(4)]
        for dy in range(height):
            off = 0 if dy < height - 2 else (1 if dy == height - 2 else 2)
            p = (x + bend_dx * off, y + dy, z + bend_dz * off)
            if dy > 0 and not _replaceable(idata, read_fn(p)):
                return None
            trunks.append(p)
        tx, _, tz = trunks[-1]
        for dy, r in ((-1, 2), (0, 2), (1, 1)):
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if abs(dx) + abs(dz) <= r + 1:
                        leaves.append((tx + dx, y + height - 1 + dy, tz + dz))
    elif species in ("red_mushroom", "brown_mushroom"):
        for dy in range(height):
            p = (x, y + dy, z)
            if dy > 0 and not _replaceable(idata, read_fn(p)):
                return None
            trunks.append(p)
        cap_y = y + height
        if species == "brown_mushroom":
            for dx in range(-2, 3):
                for dz in range(-2, 3):
                    if abs(dx) == 2 and abs(dz) == 2:
                        continue
                    leaves.append((x + dx, cap_y, z + dz))
        else:
            for dx in range(-1, 2):
                for dz in range(-1, 2):
                    leaves.append((x + dx, cap_y, z + dz))
            for dy in (1, 2):
                for sx_off, sz_off in ((-2, 0), (2, 0), (0, -2), (0, 2)):
                    leaves.append((x + sx_off, cap_y - dy, z + sz_off))
                    leaves.append((x + (1 if sx_off > 0 else -1 if sx_off < 0 else sx_off), cap_y - dy, z + (1 if sz_off > 0 else -1 if sz_off < 0 else sz_off)))
    elif species == "spruce":
        for dy in range(height):
            p = (x, y + dy, z)
            if dy > 0 and not _replaceable(idata, read_fn(p)):
                return None
            trunks.append(p)
        for dy, r in ((2, 2), (3, 1), (4, 2), (5, 1)):
            cy = y + dy
            if cy > y + height + 1:
                continue
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if abs(dx) + abs(dz) <= r + (1 if r == 2 else 0):
                        leaves.append((x + dx, cy, z + dz))
        leaves.append((x, y + height, z))
    else:
        for dy in range(height):
            p = (x, y + dy, z)
            if dy > 0 and not _replaceable(idata, read_fn(p)):
                return None
            trunks.append(p)
        top_y = y + height - 1
        for dy, r in ((-2, 2), (-1, 2), (0, 1), (1, 1)):
            cy = top_y + dy
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if abs(dx) == r and abs(dz) == r and (dy == 1 or rng.randrange(2) == 0):
                        continue
                    leaves.append((x + dx, cy, z + dz))
        if species in ("crimson", "warped"):
            extras[(x + 1, top_y - 1, z)] = pal["shroomlight"]

    out: dict[tuple[int, int, int], int] = {}
    trunk_set = set(trunks)
    # Place leaves first (only into replaceable blocks), then trunks & extras
    for lp in leaves:
        if lp in trunk_set or lp in out:
            continue
        if min_y <= lp[1] <= max_y and _replaceable(idata, read_fn(lp)):
            if species == "azalea" and rng.randrange(4) == 0:
                out[lp] = pal["flowering_azalea_leaves"]
            else:
                out[lp] = leaf_state
    for lp, st in extras.items():
        if lp not in trunk_set and min_y <= lp[1] <= max_y and _replaceable(idata, read_fn(lp)):
            out[lp] = st
    for tp in trunks:
        out[tp] = log_state
    if mega_origin is not None:
        mx, mz = mega_origin
        for dx in (0, 1):
            for dz in (0, 1):
                below = (mx + dx, y - 1, mz + dz)
                if idata.block(read_fn(below)).name == "grass_block":
                    out[below] = pal["dirt"]
    elif idata.block(read_fn((x, y - 1, z))).name == "grass_block":
        out[(x, y - 1, z)] = pal["dirt"]

    if max_changes is not None and len(out) > max_changes:
        # Preserve trunks + dirt; trim outermost leaves to satisfy atomic cap
        must = set(trunks) | ({(x, y - 1, z)} if (x, y - 1, z) in out else set())
        trimmed = {k: v for k, v in out.items() if k in must}
        remain = max_changes - len(trimmed)
        if remain > 0:
            for k, v in sorted(out.items(), key=lambda kv: (kv[0][0] - x) ** 2 + (kv[0][2] - z) ** 2 + abs(kv[0][1] - (y + height - 1))):
                if k not in trimmed:
                    trimmed[k] = v
                    remain -= 1
                    if remain == 0:
                        break
        out = trimmed

    return out
