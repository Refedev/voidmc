"""Compact farm-animal spawning data, loaded only by the optional policy."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from types import MappingProxyType

from .blocks import MAX_STATE
from .sheep import sheep_spawn_colors, roll_spawn_color


@dataclass(frozen=True, slots=True)
class SpawnPack:
    kind: str
    minimum: int
    maximum: int


@dataclass(frozen=True, slots=True)
class CreatureBiome:
    climate: str
    entries: tuple

    def choose(self, rng):
        draw = rng.randrange(self.entries[-1][0])
        return next(pack for stop, pack in self.entries if draw < stop)

    def allows(self, pack):
        return any(entry == pack for _, entry in self.entries)


class PassiveSpawnData:
    __slots__ = ('biomes', 'floor', 'open_mask', 'category_members', 'category_cap',
                 'distance', 'min_light', 'colors')

    def __init__(self):
        directory = Path(__file__).parents[1]/'data'
        raw = json.loads((directory/'passive_spawning.json').read_bytes())
        if (raw['minecraft'], raw['protocol'], raw['states']) != ('26.1', 775, MAX_STATE+1):
            raise ValueError('Wrong creature spawn data version')
        mask = (directory/'passive_spawn_open.bin').read_bytes()
        if len(mask) != (MAX_STATE+8)//8 or hashlib.sha256(mask).hexdigest() != raw['empty_sha256']:
            raise ValueError('Malformed creature spawn mask')
        self.open_mask = mask
        self.floor = MappingProxyType({name: frozenset(states) for name, states in raw['floor'].items()})
        self.biomes = MappingProxyType({name: CreatureBiome(row['climate'], tuple(
            (stop, None if kind is None else SpawnPack(kind, low, high))
            for stop, kind, low, high in row['weighted'])) for name, row in raw['biomes'].items()})
        self.category_members = frozenset(raw['category_members'])
        self.category_cap = raw['category_cap']
        self.distance = raw['despawn_distance']
        self.min_light = raw['min_light']
        self.colors = sheep_spawn_colors()

    def open(self, state):
        return bool(self.open_mask[state >> 3] & (1 << (state & 7)))

    def sheep_color(self, climate, rng):
        return roll_spawn_color(self.colors[climate], rng)


@lru_cache(maxsize=1)
def passive_spawn_data():
    return PassiveSpawnData()
