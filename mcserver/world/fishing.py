"""26.1 fishing calculations over shared block, item and enchantment data."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from ..game_data import game_data
from ..interaction_data import interaction_data
from ..protocol.packets.gameplay import ItemStack
from .experience import f32
from .fire import fluid_data
from .native_math import trig_lookup


_DATA = Path(__file__).parents[1] / 'data'
_RAD = f32(math.pi / 180)


def random_float(rng):
    return int(rng.random() * (1 << 24)) / (1 << 24)


def cast_motion(position, eye, yaw, pitch, rng):
    horizontal = f32(f32(-yaw * _RAD) - f32(math.pi))
    vertical = f32(-pitch * _RAD)
    sin_yaw, cos_yaw = trig_lookup(horizontal), trig_lookup(horizontal, True)
    sin_pitch, cos_pitch = trig_lookup(vertical), trig_lookup(vertical, True)
    rise = f32(sin_pitch / cos_pitch) if cos_pitch else math.copysign(5., sin_pitch)
    direction = (-sin_yaw, min(5., max(-5., rise)), -cos_yaw)
    scale = .6 / math.sqrt(sum(value * value for value in direction))
    velocity = tuple(value * (scale + .5 + (rng.random() - rng.random()) * .0103365) for value in direction)
    x, y, z = position
    return (x - .3 * sin_yaw, y + eye, z - .3 * cos_yaw), velocity


def pull_vector(owner, hook, *, catch=False):
    dx, dy, dz = (a - b for a, b in zip(owner, hook))
    lift = .08 * math.sqrt(math.sqrt(dx * dx + dy * dy + dz * dz)) if catch else 0.
    return .1 * dx, .1 * dy + lift, .1 * dz


@dataclass(slots=True, eq=False)
class FishCycle:
    wait: int = 0
    approach: int = 0
    bite: int = 0
    angle: float = 0.

    def advance(self, rng, lure, *, raining, sky):
        rate = 1 + (random_float(rng) < f32(.25) and raining) - (random_float(rng) < f32(.5) and not sky)
        if self.bite:
            self.bite -= 1
            if not self.bite:
                self.wait = self.approach = 0
                return 'miss'
        elif self.approach > 0:
            self.approach -= rate
            if self.approach <= 0:
                self.bite = rng.randrange(20, 41)
                return 'bite'
            self.angle = f32(self.angle + f32((rng.random() - rng.random()) * 9.188))
            return 'wake'
        elif self.wait > 0:
            self.wait -= rate
            chance = f32(.15)
            for limit, factor in ((20, .05), (40, .02), (60, .01)):
                if self.wait < limit:
                    chance = f32(chance + f32((limit - self.wait) * f32(factor)))
                    break
            splash = random_float(rng) < chance
            if self.wait <= 0:
                self.angle = f32(random_float(rng) * 360.)
                self.approach = rng.randrange(20, 81)
            return 'splash' if splash else None
        else:
            self.wait = rng.randrange(100, 601) - lure
        return None


def _weighted(rows, rng):
    if len(rows) == 1:
        return rows[0][0]
    choice = rng.randrange(sum(weight for _, weight in rows))
    for value, weight in rows:
        if choice < weight:
            return value
        choice -= weight
    raise ValueError('invalid fishing loot weights')


class FishingRules:
    __slots__ = ('data', 'water_classes', 'fluids', 'water_block', 'items', 'book', 'enchants', 'conflicts')

    def __init__(self):
        self.data = json.loads((_DATA / 'fishing.json').read_bytes())
        if (self.data['minecraft'], self.data['protocol']) != ('26.1', 775):
            raise ValueError('fishing data does not match protocol 775')
        self.water_classes = (_DATA / 'fishing_open_water.bin').read_bytes()
        self.fluids = fluid_data()
        self.water_block = interaction_data().by_name['water']
        self.items = game_data()
        self.book = self.items.item_id('book')
        self.enchants = {int(key): values for key, values in self.data.pop('enchants').items()}
        self.conflicts = {int(key): mask for key, mask in self.data.pop('conflicts').items()}

    def water_height(self, world, cell):
        x, y, z = cell
        amount = self.fluids[world.get_block(x, y, z)]
        if not 1 <= amount <= 8:
            return 0.
        above = self.fluids[world.get_block(x, y + 1, z)]
        return 1. if 1 <= above <= 8 else f32(amount / 9)

    def open_water(self, world, cell):
        x, y, z = cell
        above = False
        packed = self.water_classes
        for by in range(y - 1, y + 3):
            layer = 0
            for bz in range(z - 2, z + 3):
                for bx in range(x - 2, x + 3):
                    state = world.get_block(bx, by, bz)
                    kind = (packed[state >> 2] >> (2 * (state & 3))) & 3
                    if not kind or (layer and kind != layer):
                        return False
                    layer = kind
            if (by == y - 1 and layer != 2) or (above and layer == 2):
                return False
            above = layer == 1
        return True

    def bonuses(self, rod):
        values = dict(rod.enchantments)
        (lure, _, seconds), (luck, _, points) = self.data['bonuses']
        return int(values.get(lure, 0) * seconds * 20), int(values.get(luck, 0) * points)

    def enchant(self, item, rng):
        enchantability, bands = self.enchants[item.item_id]
        bound = enchantability // 4 + 1
        level = 31 + rng.randrange(bound) + rng.randrange(bound)
        spread = f32(f32(f32(random_float(rng) + random_float(rng)) - 1.) * f32(.15))
        level = math.floor(f32(level + f32(level * spread)) + .5)
        for upper, candidates in bands:
            if level < upper:
                break
        # WeightedRandom consumes a draw even for a single candidate.
        def select(entries):
            offset = rng.randrange(sum(weight for _, _, weight in entries))
            for key, rank, weight in entries:
                if offset < weight:
                    return key, rank
                offset -= weight
            raise ValueError('invalid fishing enchantment weights')

        if not candidates:
            return item
        chosen = [select(candidates)]
        while rng.randrange(50) <= level:
            incompatible = self.conflicts[chosen[-1][0]]
            candidates = [row for row in candidates if not incompatible & (1 << row[0])]
            if not candidates:
                break
            chosen.append(select(candidates))
            level //= 2
        if item.item_id == self.book:
            return ItemStack(self.data['enchanted_book']).with_stored_enchantments(chosen)
        return item.with_enchantments(chosen)

    def catch(self, rng, *, open_water, luck, jungle):
        available = []
        for weight, quality, treasure, choices in self.data['loot']:
            adjusted = math.floor(f32(weight + f32(quality * luck)))
            if adjusted > 0 and (open_water or not treasure):
                available.append((choices, adjusted))
        if not available:
            return None
        group = _weighted(available, rng)
        item_id, _, count, damage, potion, enchanted, _ = _weighted(
            [(row, row[1]) for row in group if jungle or not row[-1]], rng)
        result = ItemStack(item_id, count)
        if damage:
            maximum = self.items.item_info(item_id)[0]
            used = math.floor(f32(f32(1. - f32(random_float(rng) * f32(damage))) * maximum))
            # The canonical inventory represents only usable damageable stacks.
            result = result.with_damage(min(maximum - 1, used))
        if potion is not None:
            result = result.with_potion(potion)
        return self.enchant(result, rng) if enchanted else result


@lru_cache(maxsize=1)
def fishing_rules():
    return FishingRules()
