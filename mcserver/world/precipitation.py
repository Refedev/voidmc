"""Native 26.1 surface choices and compact chunk surveys for weather work."""
from functools import lru_cache
import hashlib
from itertools import islice
import json
import math
from pathlib import Path

from ..interaction_data import interaction_data
from ..protocol.buffer import PacketReader
from .blocks import AIR_STATES, MAX_STATE
from .encoding import _read_palette, _section_counts, _section_values
from .experience import f32
from .light_data import light_data
from .weather_climate import MOTION_BLOCKING, RAIN, SNOW


SUPPORT, WATER, SNOWY_TOP = 1, 2, 4
FREEZE, ACCUMULATE, FILL = 1, 2, 4
ALL_EFFECTS = FREEZE | ACCUMULATE | FILL
_FILL_CHANCE = {RAIN: f32(.05), SNOW: f32(.1)}


class PrecipitationData:
    __slots__ = ('flags', 'ice', 'snow', 'layers', 'source_water', 'fills', 'fill_states', 'snowy', 'miss_log')

    def __init__(self):
        root = Path(__file__).parents[1] / 'data'
        source = json.loads((root / 'precipitation.json').read_bytes())
        raw = (root / 'precipitation_flags.bin').read_bytes()
        if ((source['minecraft'], source['protocol']) != ('26.1', 775) or len(raw) != (MAX_STATE+2)//2
                or hashlib.sha256(raw).hexdigest() != source['flags_sha256']):
            raise ValueError('Precipitation data does not match Java 26.1')
        self.flags = raw
        blocks = interaction_data().by_name
        self.ice = source['ice']
        self.snow = tuple(blocks['snow'].state(layers=count) for count in range(1, 9))
        if [self.snow[0], self.snow[-1]] != source['snow']:
            raise ValueError('Snow states do not match Java 26.1')
        self.layers = {state: count for count, state in enumerate(self.snow, 1)}
        self.source_water = blocks['water'].state(level=0)
        empty = blocks['cauldron'].default
        self.fills = {}
        for kind, name in ((RAIN, 'water_cauldron'), (SNOW, 'powder_snow_cauldron')):
            block = blocks[name]
            self.fills[empty, kind] = block.state(level=1)
            for level in (1, 2):
                self.fills[block.state(level=level), kind] = block.state(level=level + 1)
        self.fill_states = frozenset(state for state, _ in self.fills)
        self.snowy = {state: (dry, white) for dry, white in source['snowy_blocks'] for state in (dry, white)}
        self.miss_log = math.log1p(-1 / source['attempt_bound'])

    def state_flags(self, state):
        return (self.flags[state >> 1] >> (4 * (state & 1))) & 15

    def snow_cover(self, floor, top):
        variants = self.snowy.get(floor)
        if variants is None:
            return floor
        return variants[bool(self.state_flags(top) & SNOWY_TOP)]

    def outcome(self, floor, top, *, freeze, snow, floor_kind, neighbours, lights, limit, draw):
        """Evaluate the below/above cells in the native order for one attempt."""
        low, high = lights
        if freeze and low < 10 and floor == self.source_water and not neighbours:
            floor = self.ice
        if snow and high < 10 and limit and self.state_flags(floor) & SUPPORT:
            layers = self.layers.get(top, 0)
            if layers < min(limit, 8) and (layers or top in AIR_STATES):
                top = self.snow[layers]
                floor = self.snow_cover(floor, top)
        result = self.fills.get((floor, floor_kind))
        if result is not None and draw() < _FILL_CHANCE[floor_kind]:
            floor = result
        return floor, top

    def next_trial(self, tick, offset, slots, draw):
        skipped = math.floor(math.log1p(-draw) / self.miss_log)
        elapsed, slot = divmod(offset + skipped, slots)
        return tick + elapsed, slot

    def _classify(self, panels, biomes, ceiling, profiles, sea):
        can_freeze = can_snow = wet = False
        for identity in biomes:
            profile = profiles[identity]
            if profile is not None:
                cold = profile.could_freeze(ceiling, sea)
                can_freeze |= cold
                wet |= profile.wet
                can_snow |= profile.wet and cold
        if not wet and not can_freeze:
            return 0
        height_flags = light_data().heights
        found = 0
        desired = (FREEZE if can_freeze else 0) | (ACCUMULATE if can_snow else 0) | (FILL if wet else 0)
        for palette in panels:
            if palette is None:
                # Direct palettes omit the small lookup table. Keep the chunk
                # eligible without expanding all of its packed block indices.
                return desired
            for state in palette:
                if state == self.source_water:
                    found |= FREEZE
                if height_flags[state] & MOTION_BLOCKING:
                    found |= ACCUMULATE
                if state in self.fill_states:
                    found |= FILL
                if found & desired == desired:
                    return desired
        return found & desired

    def survey(self, encoder, content, profiles, sea):
        """Inspect existing outgoing palettes without materializing a chunk."""
        if content is encoder.empty_data:
            return 0
        reader = PacketReader(content)
        panels, biomes = [], set()
        ceiling = encoder.min_y
        for section in range(encoder.section_count):
            if content.startswith(encoder.empty_section, reader.pos):
                reader.pos += len(encoder.empty_section)
                biomes.add(encoder.biome_id)
                continue
            nonair, _ = _section_counts(reader)
            palette, offset, bits = _read_palette(reader, 4096, 4, 8, 15)
            if nonair:
                panels.append(palette)
                ceiling = encoder.min_y + (section + 1)*16
            palette, offset, bits = _read_palette(reader, 64, 1, 3, encoder.biome_bits)
            if palette is None:
                biomes.update(state for _, state in islice(_section_values(content, offset, bits), 64))
            else:
                biomes.update(palette)
        return self._classify(panels, biomes, ceiling, profiles, sea) if panels else 0

    def survey_blocks(self, blocks, encoder, profiles, sea):
        if not blocks._sections:
            return 0
        from .biomes import BiomeSection

        biomes = {encoder.biome_id}
        for section in (blocks.biomes, *blocks._biomes.values()):
            if isinstance(section, bytes):
                section = BiomeSection.decode(section, len(profiles))
            if section is not None:
                biomes.update(section.palette)
        panels = (([state >> 1 for state, count in zip(section.palette, section.counts) if count]
                   if len(section.palette) <= 256 else None) for section in blocks._sections.values())
        ceiling = encoder.min_y + (max(blocks._sections) + 1)*16
        return self._classify(panels, biomes, ceiling, profiles, sea)


@lru_cache(maxsize=1)
def precipitation_data():
    return PrecipitationData()
