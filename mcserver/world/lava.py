"""26.1 lava geometry and contact reactions over a bounded block plan."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from ..modules.block_rules import BlockPlan, FACES, _Context, offset
from .blocks import AIR_STATES, MAX_STATE
from .water import HORIZONTAL, _FlowGeometry, liquid_amount


_CONTACT_FACES = (1, *HORIZONTAL)


@dataclass(frozen=True, slots=True)
class LavaData:
    host_mask: bytes
    profiles: tuple
    source_conversion: bool
    fizz: int


@lru_cache(maxsize=1)
def lava_data():
    directory = Path(__file__).parents[1]/'data'
    data = json.loads((directory/'lava.json').read_bytes())
    mask = (directory/'lava_host.bin').read_bytes()
    if (data['minecraft'], data['protocol'], data['states']) != ('26.1', 775, MAX_STATE+1):
        raise ValueError('lava data does not match the protocol')
    if len(mask) != (MAX_STATE+8)//8 or hashlib.sha256(mask).hexdigest() != data['host_sha256']:
        raise ValueError('invalid lava host mask')
    profiles = tuple((ticks/20, slope, decay) for key in ('false', 'true')
                     for ticks, slope, decay in (data['environment'][key],))
    return LavaData(mask, profiles, data['source_conversion'], data['fizz'])


class LavaRules(_FlowGeometry):
    conversion_rule = 'lava_source_conversion'

    def __init__(self, water, *, source_conversion=None):
        self.water = water
        self.basic, self.blocks = water.basic, water.blocks
        data = self.data = lava_data()
        self.source_conversion = data.source_conversion if source_conversion is None else bool(source_conversion)
        states = water.data.by_name
        lava = states['lava']
        self.first, self.last = lava.minimum, lava.maximum
        if tuple(lava.state(level=level) for level in range(16)) != tuple(range(self.first, self.last+1)):
            raise ValueError('unexpected 26.1 lava state order')
        self.obsidian = states['obsidian'].default
        self.cobble = states['cobblestone'].default
        self.basalt = states['basalt'].state(axis='y')
        self.stone = states['stone'].default
        self.ice = states['blue_ice'].default
        self.soil = states['soul_soil'].default

    def profile(self, instance):
        dimension = instance.server.registries.entry('minecraft:dimension_type', instance.encoder.dimension)
        attrs = dimension['value'].get('attributes', {}).get('value', {})
        fast = attrs.get('minecraft:gameplay/fast_lava', {}).get('value') == 1
        return self.data.profiles[fast]

    def level(self, state):
        return state-self.first if self.first <= state <= self.last else None

    def rises(self, ctx, position):
        old = self.level(ctx.original(position))
        new = self.level(ctx.read(position))
        return (old is not None and new is not None and new < old < 8
                and self.level(ctx.read(offset(position, FACES[1]))) is None)

    def _host(self, state, level):
        return bool(self.data.host_mask[state >> 3] & (1 << (state & 7)))

    def _water_at(self, state):
        return self.basic.fluid(state) and self.water.level(state) is not None

    def reaction(self, ctx, position):
        level = self.level(ctx.read(position))
        if level is None:
            return None
        soil = ctx.read(offset(position, FACES[0])) == self.soil
        for face in _CONTACT_FACES:
            neighbor = ctx.read(offset(position, FACES[face]))
            if self._water_at(neighbor):
                return self.obsidian if level == 0 else self.cobble
            if soil and neighbor == self.ice:
                return self.basalt
        return None

    def contacts(self, ctx):
        """Resolve neighbor reactions in the same transaction as a block edit."""
        candidates = {}
        for pos, state in ctx.changes.items():
            if self.level(state) is not None:
                candidates[pos] = None
            elif state == self.soil:
                candidates[offset(pos, FACES[1])] = None
            elif state == self.ice or self._water_at(state):
                for face in _CONTACT_FACES:
                    candidates[offset(pos, FACES[face ^ 1])] = None
        steam = []
        for pos in candidates:
            if (state := self.reaction(ctx, pos)) is not None:
                ctx.put(pos, state)
                steam.append(pos)
        return tuple(steam)

    def _hole(self, ctx, position):
        below = offset(position, FACES[0])
        if below[1] < ctx.instance.encoder.min_y:
            return True
        state = ctx.read(below)
        return self._pass(ctx, position, 0) and (self.level(state) is not None or self._host(state, 8))

    def _spread_sides(self, ctx, position, level, slope, decay, steam):
        if liquid_amount(level) <= decay:
            return
        best = 1000
        changes = []
        for face in HORIZONTAL:
            target = offset(position, FACES[face])
            state = ctx.read(target)
            if self.level(state) == 0 or not self._host(state, 1) or not self._pass(ctx, position, face):
                continue
            new_level = self._new_level(ctx, target, decay)
            if new_level is None:
                continue
            distance = self._slope(ctx, target, face ^ 1, slope)
            if distance < best:
                changes.clear()
                best = distance
            if distance == best and self.level(state) is None and not self._water_at(state):
                changes.append((target, state, new_level))
        for target, old, new_level in changes:
            ctx.put(target, self.first+new_level)
            if old not in AIR_STATES:
                steam.append(target)

    def plan(self, instance, position):
        ctx = _Context(instance)
        plan = BlockPlan(ctx, 'lava', (position,))
        level = self.level(ctx.read(position))
        if level is None:
            return plan, ()
        if (reaction := self.reaction(ctx, position)) is not None:
            ctx.put(position, reaction)
            return self.blocks.finish(plan), (position,)
        _, slope, decay = self.profile(instance)
        if level:
            level = self._new_level(ctx, position, decay)
            ctx.put(position, 0 if level is None else self.first+level)
            if level is None:
                return self.blocks.finish(plan), ()

        steam = []
        below = offset(position, FACES[0])
        state = ctx.read(below)
        down = below[1] < instance.encoder.min_y
        if self.level(state) is None and self._host(state, 8) and self._pass(ctx, position, 0):
            new_level = self._new_level(ctx, below, decay)
            if new_level is not None:
                down = True
                if self._water_at(state):
                    if self.water.water.minimum <= state <= self.water.water.maximum:
                        ctx.put(below, self.stone)
                else:
                    ctx.put(below, self.first+new_level)
                if state not in AIR_STATES:
                    steam.append(below)
        if down:
            sideways = self._source_neighbors(ctx, position) >= 3
        else:
            sideways = level == 0 or not self._hole(ctx, position)
        if sideways:
            self._spread_sides(ctx, position, level, slope, decay, steam)
        return self.blocks.finish(plan), tuple(steam)
