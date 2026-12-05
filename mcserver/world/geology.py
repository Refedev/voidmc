"""Vanilla-inspired 26.1 Overworld ore distribution and underground stone pockets.

Places realistic triangular & uniform vertical ore bands (coal, copper, iron,
gold, redstone, lapis, diamond, emerald) across the entire stone/deepslate column
including high hills and exposed cave walls, plus granite/diorite/andesite/tuff
geological pockets. Deterministic per chunk and shared with scalar `state_at`.
"""
from __future__ import annotations

from functools import lru_cache

from ..interaction_data import interaction_data

# Compact 3D ore vein shapes (rotated/flipped across 4 variants per shape)
_SINGLE = ((0, 0, 0), (0, 1, 0))
_SMALL = ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1))
_MED = (
    (-1, 0, 0), (0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0),
    (0, 0, 1), (-1, 0, 1), (0, -1, 0),
)
_LARGE = (
    (-2, 0, 0), (-1, 0, 0), (0, 0, 0), (1, 0, 0), (2, 0, 0),
    (-1, 1, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1), (1, 0, 1),
    (-1, 0, -1), (0, -1, 0), (1, -1, 0), (0, 1, 1),
)
_POCKET = (
    (-2, 0, 0), (-1, 0, 0), (0, 0, 0), (1, 0, 0), (2, 0, 0),
    (-1, 0, -1), (0, 0, -1), (1, 0, -1), (-1, 0, 1), (0, 0, 1), (1, 0, 1),
    (-1, 1, 0), (0, 1, 0), (1, 1, 0), (0, 1, -1), (0, 1, 1),
    (-1, -1, 0), (0, -1, 0), (1, -1, 0), (0, -1, -1), (0, -1, 1),
)


def _rotations(shape: tuple[tuple[int, int, int], ...]):
    return tuple(
        tuple((dz if swap else dx, dy, (dx if swap else dz) * sign) for dx, dy, dz in shape)
        for swap in (False, True)
        for sign in (-1, 1)
    )


_SHAPES = {
    "single": _rotations(_SINGLE),
    "small": _rotations(_SMALL),
    "med": _rotations(_MED),
    "large": _rotations(_LARGE),
    "pocket": _rotations(_POCKET),
}

# (salt, mineral, count_per_chunk, min_y, max_y, peak_y_or_None, shape_key, raw_block_chance)
# Modeled closely on Minecraft Java 1.18+/26.1 Overworld ore distribution.
_ORE_SPECS: tuple[tuple, ...] = (
    # Coal: abundant in hills, surface caves, and upper stone
    (301, "coal", 10, 0, 112, 48, "large", 0),
    (302, "coal", 6, 64, 128, None, "large", 0),
    # Copper: rich triangular band around Y=48 (great in surface caves & ravines)
    (307, "copper", 10, -16, 112, 48, "large", 20),
    # Iron: upper hills + strong middle peak at Y=16 + small deep veins
    (313, "iron", 6, 64, 128, None, "med", 0),
    (317, "iron", 10, -24, 56, 16, "med", 24),
    (319, "iron", 8, -62, 60, None, "small", 0),
    # Gold: triangular around Y=-16 + deep bottom band
    (323, "gold", 5, -62, 32, -16, "med", 0),
    (329, "gold", 2, -62, -46, None, "small", 0),
    # Redstone: uniform deep + extra bottom-weighted band
    (331, "redstone", 4, -62, 15, None, "med", 0),
    (337, "redstone", 6, -62, -28, -58, "med", 0),
    # Lapis Lazuli: peak at Y=0 + buried band
    (341, "lapis", 3, -32, 32, 0, "med", 0),
    (347, "lapis", 2, -62, 60, None, "small", 0),
    # Diamond: bottom-weighted Y=-62..16 (small + larger deep veins)
    (353, "diamond", 5, -62, 16, -58, "small", 0),
    (359, "diamond", 2, -62, -20, -58, "med", 0),
)

_ROCK_POCKETS: tuple[tuple[int, str, int, int, int], ...] = (
    (367, "granite", 2, 4, 68),
    (373, "diorite", 2, 4, 68),
    (379, "andesite", 2, 4, 68),
    (383, "tuff", 3, -60, 4),
    (389, "gravel", 2, -52, 48),
)


@lru_cache(maxsize=1)
def _extra_states() -> dict[str, int]:
    b = interaction_data().by_name
    return {
        "granite": b["granite"].default,
        "diorite": b["diorite"].default,
        "andesite": b["andesite"].default,
        "gravel": b["gravel"].default,
        "tuff": b["tuff"].default,
        "raw_iron_block": b["raw_iron_block"].default,
        "raw_copper_block": b["raw_copper_block"].default,
    }


def _pick_y(bits: int, lo: int, hi: int, peak: int | None) -> int:
    span = hi - lo + 1
    if span <= 1:
        return lo
    if peak is None:
        return lo + ((bits >> 8) % span)
    u1 = (bits >> 8) & 1023
    u2 = (bits >> 18) & 1023
    tri = (u1 + u2) >> 1  # [0..1023], peaks at 512
    if tri <= 512:
        return lo + ((peak - lo) * tri) // 512
    return peak + ((hi - peak) * (tri - 512)) // 511


def is_deepslate_at(generator, x: int, y: int, z: int) -> bool:
    """Blended 8-block stone-to-deepslate transition matching vanilla Y=0..8."""
    rb = generator.rock_boundary
    if y < rb:
        return True
    if y >= rb + 8:
        return False
    return (generator._hash(x, z, 293 + y) & 7) >= (y - rb)


def _chunk_veins(generator, cx: int, cz: int, min_y: int, max_y: int, *, biome_hint: str | None = None):
    """Yield `(wx, wy, wz, mineral, offsets, raw_block_flag)` for chunk `(cx, cz)`."""
    x0, z0 = cx * 16, cz * 16
    for salt, mineral, count, lo_y, hi_y, peak_y, shape_key, raw_mod in _ORE_SPECS:
        lo = max(min_y + 1, lo_y)
        hi = min(max_y, hi_y)
        if lo > hi:
            continue
        variants = _SHAPES[shape_key]
        for idx in range(count):
            bits = generator._hash(cx * 31 + idx, cz * 17 + salt, salt + idx * 13)
            lx = bits & 15
            lz = (bits >> 4) & 15
            wy = _pick_y(bits, lo, hi, peak_y)
            offsets = variants[(bits >> 28) & 3]
            use_raw = raw_mod > 0 and ((bits >> 24) % raw_mod == 0)
            yield x0 + lx, wy, z0 + lz, mineral, offsets, use_raw

    # Biome-specific bonus ores: Emerald in stony_peaks / meadow, extra Gold in badlands
    bname = biome_hint if biome_hint is not None else generator.biome_at(x0 + 8, z0 + 8)
    if bname in ("stony_peaks", "meadow"):
        variants = _SHAPES["single"]
        lo = max(min_y + 1, -16)
        hi = min(max_y, 128)
        if lo <= hi:
            for idx in range(6):
                bits = generator._hash(cx * 29 + idx, cz * 19 + 397, 397 + idx * 11)
                lx = bits & 15
                lz = (bits >> 4) & 15
                wy = _pick_y(bits, lo, hi, min(hi, max(lo, 64)))
                yield x0 + lx, wy, z0 + lz, "emerald", variants[(bits >> 28) & 3], False
    elif bname == "badlands":
        variants = _SHAPES["med"]
        lo = max(min_y + 1, 32)
        hi = min(max_y, 112)
        if lo <= hi:
            for idx in range(7):
                bits = generator._hash(cx * 23 + idx, cz * 13 + 401, 401 + idx * 11)
                lx = bits & 15
                lz = (bits >> 4) & 15
                wy = _pick_y(bits, lo, hi, None)
                yield x0 + lx, wy, z0 + lz, "gold", variants[(bits >> 28) & 3], False


def state_at(generator, x: int, y: int, z: int) -> int:
    """Scalar block lookup consistent with `decorate()` for underground stone/deepslate."""
    deep = is_deepslate_at(generator, x, y, z)
    table = generator.geology
    result = table["deepslate"] if deep else generator.materials["stone"]
    extra = _extra_states()
    cx0, cz0 = x // 16, z // 16
    min_y = generator.rock_boundary - 64
    max_y = generator.sea_level + 66

    # Check rock pockets in this chunk
    for salt, rname, count, lo_y, hi_y in _ROCK_POCKETS:
        if not lo_y - 1 <= y <= hi_y + 1:
            continue
        variants = _SHAPES["pocket"]
        for idx in range(count):
            bits = generator._hash(cx0 * 37 + idx, cz0 * 19 + salt, salt + idx * 7)
            px = cx0 * 16 + (bits & 15)
            pz = cz0 * 16 + ((bits >> 4) & 15)
            py = _pick_y(bits, lo_y, hi_y, None)
            if abs(py - y) <= 1 and abs(px - x) <= 2 and abs(pz - z) <= 2:
                if (x - px, y - py, z - pz) in variants[(bits >> 28) & 3]:
                    result = extra[rname]

    # Check ores in this chunk (ores win over rock pockets, matching decorate order)
    for vx, vy, vz, mineral, offsets, use_raw in _chunk_veins(generator, cx0, cz0, min_y, max_y):
        if abs(vy - y) <= 1 and abs(vx - x) <= 2 and abs(vz - z) <= 2:
            if (x - vx, y - vy, z - vz) in offsets:
                if use_raw and x == vx and y == vy and z == vz:
                    if mineral == "iron":
                        return extra["raw_iron_block"]
                    if mineral == "copper":
                        return extra["raw_copper_block"]
                return table[("deepslate_" if deep else "") + mineral + "_ore"]
    return result


def decorate(generator, chunk, cx: int, cz: int, *, biome_hint: str | None = None) -> None:
    """Stamp geological rock pockets and rich 26.1 ore veins into stone/deepslate."""
    x0, z0 = cx * 16, cz * 16
    min_y = chunk.min_y
    low = min_y + 1
    high = min_y + chunk.height - 2
    stone = generator.materials["stone"]
    deepslate = generator.geology["deepslate"]
    rb = generator.rock_boundary
    geo = generator.geology
    extra = _extra_states()
    sections = chunk._sections
    deep_packed = (deepslate << 1)
    stone_packed = (stone << 1)
    hfn = generator._hash

    # 1. Blend stone -> deepslate across Y = rb .. rb + 7 directly on section
    if low <= rb + 7 and rb <= high:
        for wy in range(max(low, rb), min(high, rb + 7) + 1):
            si, ly = divmod(wy - min_y, 16)
            sec = sections.get(si)
            if sec is None or not sec.nonair:
                continue
            if not sec.bits and sec.palette[0] != stone_packed:
                continue
            thresh = wy - rb
            salt = 293 + wy
            row_off = ly << 8
            for lz in range(16):
                wz = z0 + lz
                z_off = row_off + (lz << 4)
                for lx in range(16):
                    idx = z_off + lx
                    if sec.value(idx) == stone_packed:
                        if (hfn(x0 + lx, wz, salt) & 7) >= thresh:
                            sec.set(idx, deepslate, False)

    # 2. Scattered bedrock floor gradient Y = low .. low + 3 directly on section 0
    bedrock = generator.materials["bedrock"]
    sec0 = sections.get(0)
    if sec0 is not None:
        for wy in range(low, min(high, low + 3) + 1):
            chance = low + 4 - wy
            salt = 271 + wy
            row_off = (wy - min_y) << 8
            for lz in range(16):
                wz = z0 + lz
                z_off = row_off + (lz << 4)
                for lx in range(16):
                    if (hfn(x0 + lx, wz, salt) % 5) < chance:
                        sec0.set(z_off + lx, bedrock, False)

    # 3. Underground rock pockets (granite, diorite, andesite, tuff, gravel)
    hosts = {stone, deepslate}
    for salt, rname, count, lo_y, hi_y in _ROCK_POCKETS:
        lo = max(low + 3, lo_y)
        hi = min(high, hi_y)
        if lo > hi:
            continue
        rstate = extra[rname]
        variants = _SHAPES["pocket"]
        for idx in range(count):
            bits = hfn(cx * 37 + idx, cz * 19 + salt, salt + idx * 7)
            px = bits & 15
            pz = (bits >> 4) & 15
            py = _pick_y(bits, lo, hi, None)
            for dx, dy, dz in variants[(bits >> 28) & 3]:
                lx, wy, lz = px + dx, py + dy, pz + dz
                if 0 <= lx < 16 and 0 <= lz < 16 and low + 2 <= wy <= high:
                    si, ly = divmod(wy - min_y, 16)
                    sec = sections.get(si)
                    if sec is not None and (sec.value((ly << 8) + (lz << 4) + lx) >> 1) in hosts:
                        sec.set((ly << 8) + (lz << 4) + lx, rstate, False)

    # 4. Rich 26.1 ore veins (replaces stone, deepslate, tuff, granite, diorite, andesite)
    ore_hosts = {stone, deepslate, extra["tuff"], extra["granite"], extra["diorite"], extra["andesite"]}
    raw_iron = extra["raw_iron_block"]
    raw_copper = extra["raw_copper_block"]
    for wx, wy, wz, mineral, offsets, use_raw in _chunk_veins(generator, cx, cz, low + 2, high, biome_hint=biome_hint):
        ox, oz = wx - x0, wz - z0
        normal_ore = geo[mineral + "_ore"]
        deep_ore = geo["deepslate_" + mineral + "_ore"]
        for dx, dy, dz in offsets:
            lx, ty, lz = ox + dx, wy + dy, oz + dz
            if 0 <= lx < 16 and 0 <= lz < 16 and low + 2 <= ty <= high:
                si, ly = divmod(ty - min_y, 16)
                sec = sections.get(si)
                if sec is None:
                    continue
                bidx = (ly << 8) + (lz << 4) + lx
                cur = sec.value(bidx) >> 1
                if cur in ore_hosts:
                    if use_raw and dx == 0 and dy == 0 and dz == 0:
                        if mineral == "iron":
                            sec.set(bidx, raw_iron, False)
                            continue
                        if mineral == "copper":
                            sec.set(bidx, raw_copper, False)
                            continue
                    sec.set(bidx, deep_ore if (cur == deepslate or ty < rb) else normal_ore, False)
