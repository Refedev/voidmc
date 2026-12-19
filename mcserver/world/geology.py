"""Vanilla-inspired 26.1 Overworld ore distribution and underground stone pockets.

Places realistic triangular & uniform vertical ore bands (coal, copper, iron,
gold, redstone, lapis, diamond, emerald) across the entire stone/deepslate column
including high hills and exposed cave walls, plus granite/diorite/andesite/tuff
geological pockets. Deterministic per chunk and shared with scalar `state_at`.
"""
from __future__ import annotations

from array import array
from bisect import bisect_left
from functools import lru_cache
import sys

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


def _mineral_index(generator, cx, cz, low, high):
    '''Sorted (local position, state) words for sparse queries, never a block array.'''
    cache = generator._samples
    key = ('minerals', cx, cz, low, high)
    if cache is not None:
        index = cache.get(key)
        if index is not None:
            return index

    extra = _extra_states()
    rocks = {}
    for salt, name, count, lo_y, hi_y in _ROCK_POCKETS:
        lo, hi = max(low + 3, lo_y), min(high, hi_y)
        if lo > hi:
            continue
        for i in range(count):
            bits = generator._hash(cx * 37 + i, cz * 19 + salt, salt + i * 7)
            px, pz = bits & 15, (bits >> 4) & 15
            py = _pick_y(bits, lo, hi, None)
            for dx, dy, dz in _SHAPES['pocket'][(bits >> 28) & 3]:
                x, y, z = px + dx, py + dy, pz + dz
                if 0 <= x < 16 and 0 <= z < 16 and low + 2 <= y <= high:
                    rocks.setdefault(((y - low) << 8) | (z << 4) | x, extra[name])

    ores = {}
    for vx, vy, vz, mineral, offsets, raw in _chunk_veins(generator, cx, cz, low + 2, high):
        normal = generator.geology[mineral + '_ore']
        deep = generator.geology['deepslate_' + mineral + '_ore']
        for dx, dy, dz in offsets:
            x, y, z = vx + dx, vy + dy, vz + dz
            if x >> 4 != cx or z >> 4 != cz or not low + 2 <= y <= high:
                continue
            pos = ((y - low) << 8) | ((z & 15) << 4) | (x & 15)
            if pos in ores or rocks.get(pos) == extra['gravel']:
                continue
            if raw and dx == dy == dz == 0 and mineral in ('iron', 'copper'):
                state = extra['raw_' + mineral + '_block']
            elif y < generator.rock_boundary or (pos not in rocks and is_deepslate_at(generator, x, y, z)):
                state = deep
            else:
                state = normal
            ores[pos] = state
    rocks.update(ores)
    index = array('Q', sorted((pos << 16) | state for pos, state in rocks.items()))
    if cache is not None:
        cache.put(key, index, sys.getsizeof(index) + sys.getsizeof(key) + 4 * sys.getsizeof(0))
    return index


def state_at(generator, x, y, z, encoder):
    '''Use the same dimension limits, replacement priority and biome as decorate.'''
    low = encoder.min_y + 1
    high = encoder.min_y + encoder.height - 2
    if low + 2 <= y <= high:
        index = _mineral_index(generator, x >> 4, z >> 4, low, high)
        pos = ((y - low) << 8) | ((z & 15) << 4) | (x & 15)
        i = bisect_left(index, pos << 16)
        if i < len(index) and index[i] >> 16 == pos:
            return index[i] & 65535
    if is_deepslate_at(generator, x, y, z):
        return generator.geology['deepslate']
    return generator.materials['stone']


# Byte translation tables for a 16x16 layer of generator palette indices.
_ROCK_ONLY = bytes((4,)) + bytes(255)
_SLATE_BITS = tuple(bytes(4 if (h & 7) >= ly else 0 for h in range(256)) for ly in range(8))
_BEDROCK_BITS = tuple(bytes(255 if h < chance else 0 for h in range(256)) for chance in range(5))


def blend_rock(generator, cx, cz, min_y, deep, base, bedrock_code):
    """Write gradients to temporary generator indices before section packing.

    Deep sections use 0 for rock, 1 for bedrock, 2 for air, 3 for lava
    and 4 for deepslate in the transition section. The bottom section may
    instead be a surface section in a low-sea world.
    """
    rb = generator.rock_boundary
    x0, z0 = cx * 16, cz * 16
    samples = generator._rock_samples
    if rb >= min_y:
        # Section aligned boundary, always at least 62 blocks below sea level.
        si = (rb - min_y) >> 4
        indices = deep.get(si)
        if indices is None:
            indices = deep[si] = bytearray(4096)
        for ly in range(int(rb == min_y), 8):
            start = ly << 8
            layer = indices[start:start+256]
            # Only the rock index (0) may become deepslate (4). Carved
            # air, lava and any other already assigned indices survive.
            slate = int.from_bytes(layer.translate(_ROCK_ONLY), 'little')
            if ly:
                row = samples(x0, z0, 293 + rb + ly)
                slate &= int.from_bytes(row.translate(_SLATE_BITS[ly]), 'little')
            updated = int.from_bytes(layer, 'little') | slate
            indices[start:start+256] = updated.to_bytes(256, 'little')

    # Bedrock takes precedence over caves, lava and both rock types.
    base[:256] = bytes((bedrock_code,)) * 256
    bedrock = int.from_bytes(base[:256], 'little')
    for ly in range(1, 5):
        start = ly << 8
        row = samples(x0, z0, 271 + min_y + ly, bedrock=True)
        mask = int.from_bytes(row.translate(_BEDROCK_BITS[5 - ly]), 'little')
        old = int.from_bytes(base[start:start+256], 'little')
        updated = (old & ~mask) | (bedrock & mask)
        base[start:start+256] = updated.to_bytes(256, 'little')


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
    hfn = generator._hash

    # Underground rock pockets (granite, diorite, andesite, tuff, gravel)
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

    # Rich 26.1 ore veins (replaces stone, deepslate, tuff, granite, diorite, andesite)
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
