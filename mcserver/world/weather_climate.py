"""Shared 26.1 biome climate and motion-blocking column queries."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import struct

from ..protocol.buffer import PacketReader
from .experience import f32
from .light_data import light_data


_SKEW = (math.sqrt(3) - 1) / 2
_UNSKEW = (3 - math.sqrt(3)) / 6
_GRADIENTS = ((1, 1), (-1, 1), (1, -1), (-1, -1), (1, 0), (-1, 0),
              (1, 0), (-1, 0), (0, 1), (0, -1), (0, 1), (0, -1))
WORLD_SURFACE, MOTION_BLOCKING, MOTION_BLOCKING_NO_LEAVES = 1, 2, 4
NONE, RAIN, SNOW = 0, 1, 2
COLD = f32(.15)


def _corner(permutation, i, j, x, z):
    falloff = .5 - x*x - z*z
    if falloff < 0:
        return 0.
    gx, gz = _GRADIENTS[permutation[(i + permutation[j & 255]) & 255] % 12]
    square = falloff * falloff
    return square * square * (gx*x + gz*z)


def _simplex(permutation, x, z):
    skew = (x + z) * _SKEW
    i, j = math.floor(x + skew), math.floor(z + skew)
    unskew = (i + j) * _UNSKEW
    a, b = x - (i - unskew), z - (j - unskew)
    di, dj = (1, 0) if a > b else (0, 1)
    return 70 * (_corner(permutation, i, j, a, b)
                 + _corner(permutation, i + di, j + dj, a - di + _UNSKEW, b - dj + _UNSKEW)
                 + _corner(permutation, i + 1, j + 1, a - 1 + 2*_UNSKEW, b - 1 + 2*_UNSKEW))


def _noise(recipe, x, z):
    frequency, weight, layers = recipe
    result = 0.
    for permutation in layers:
        if permutation:
            result += weight * _simplex(permutation, x*frequency, z*frequency)
        frequency /= 2
        weight *= 2
    return result


def adjusted_temperature(noise, base, frozen, position, sea_level):
    x, y, z = position
    base = f32(base)
    if frozen:
        patch = 7 * _noise(noise[1], x*.05, z*.05) + _noise(noise[2], x*.2, z*.2)
        if patch < .3 and _noise(noise[2], x*.09, z*.09) < .8:
            base = f32(.2)
    threshold = sea_level + 17
    if y > threshold:
        variation = f32(8 * _noise(noise[0], f32(x) / 8, f32(z) / 8))
        difference = f32(f32(variation + y) - threshold)
        base = f32(base - f32(f32(difference * f32(.05)) / 40))
    return base


def _lit_heightmap_value(lit, min_y: int, height: int, lx: int, lz: int, kind: int) -> int | None:
    if kind not in (WORLD_SURFACE, MOTION_BLOCKING, MOTION_BLOCKING_NO_LEAVES):
        return None
    # The light builder writes the three height-flag bits in order.
    target_pos = kind.bit_length() - 1
    raw = lit.heightmaps
    r = PacketReader(raw)
    count = r.read_varint()
    if count <= target_pos:
        return None
    bits = height.bit_length()
    per_word = 64 // bits
    expected_longs = (256 + per_word - 1) // per_word
    for idx in range(count):
        r.read_varint()  # heightmap type id
        n_longs = r.read_varint()
        if idx == target_pos:
            if n_longs != expected_longs:
                return None
            word_idx, slot = divmod(lz * 16 + lx, per_word)
            word = struct.unpack_from(">Q", raw, r.pos + word_idx * 8)[0]
            val = (word >> (slot * bits)) & ((1 << bits) - 1)
            return min_y + val
        r.pos += n_longs * 8
    return None


def column_height(world, x, z, kind=MOTION_BLOCKING):
    """Return the first block above the selected heightmap surface."""
    cx, cz = x // 16, z // 16
    if (cx, cz) not in world._modified and world.lighting is not None:
        lit = world.lighting.cached(world, cx, cz)
        if lit is not None:
            cached_h = _lit_heightmap_value(lit, world.encoder.min_y, world.encoder.height, x & 15, z & 15, kind)
            if cached_h is not None:
                return cached_h
    if (cx, cz) not in world._modified:
        from .encoding import PackedSnapshot
        snapshot = world._cached_terrain(cx, cz)
        if isinstance(snapshot, PackedSnapshot):
            return snapshot.column_height(x & 15, z & 15, light_data().heights, kind)
    return chunk_column_height(world._read_blocks(cx, cz), x & 15, z & 15, kind)


def chunk_column_height(blocks, x, z, kind=MOTION_BLOCKING):
    if kind == WORLD_SURFACE:
        return blocks.get_height(x, z)
    flags = light_data().heights
    column = z * 16 + x
    for index in sorted(blocks._sections, reverse=True):
        section = blocks._sections[index]
        if not any(flags[value >> 1] & kind and count for value, count in zip(section.palette, section.counts)):
            continue
        if not section.bits:
            return blocks.min_y + (index + 1) * 16
        for ly in range(15, -1, -1):
            if flags[section.value(ly * 256 + column) >> 1] & kind:
                return blocks.min_y + index * 16 + ly + 1
    return blocks.min_y


@dataclass(frozen=True, slots=True)
class BiomeClimate:
    base: float
    frozen: bool
    wet: bool

    def could_freeze(self, height, sea):
        base = min(self.base, f32(.2)) if self.frozen else self.base
        if height <= sea + 17:
            return base < COLD
        # The three 2D simplex corners bound |8 * noise| to less than 24.
        # Keep a small margin so float32 rounding cannot hide a candidate.
        return base - (height - sea - 17 + 24) / 800 < COLD + 1e-6


@dataclass(frozen=True, slots=True)
class ClimateData:
    noise: tuple
    biomes: dict

    def profiles(self, server):
        ids = server.registries.indices('minecraft:worldgen/biome')
        return tuple(self.biomes.get(name) for name in ids)

    def cold(self, profile, position, sea):
        return profile is not None and adjusted_temperature(
            self.noise, profile.base, profile.frozen, position, sea) < COLD

    def kind(self, profile, position, sea):
        if profile is None or not profile.wet:
            return NONE
        return SNOW if self.cold(profile, position, sea) else RAIN


@lru_cache(maxsize=1)
def climate_data():
    path = Path(__file__).parents[1] / 'data/weather_climate.json'
    raw = json.loads(path.read_bytes())
    if (raw['minecraft'], raw['protocol']) != ('26.1', 775):
        raise ValueError('Invalid 26.1 climate data')
    noise = tuple((frequency, weight, tuple(map(bytes.fromhex, tables)))
                  for frequency, weight, tables in raw['noise'])
    biomes = {name: BiomeClimate(f32(base), frozen, wet) for name, (base, frozen, wet) in raw['biomes'].items()}
    return ClimateData(noise, biomes)


