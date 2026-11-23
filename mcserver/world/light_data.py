"""Shared, optional26.1 light/height predicates. No per-state Python objects."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from .blocks import MAX_STATE


class LightData:
    __slots__ = ('properties', 'heights', 'state_patterns', 'patterns',
                 'occlusion', 'face_count', 'heightmap_ids')

    def __init__(self):
        directory = Path(__file__).parents[1] / 'data'
        metadata = json.loads((directory / 'lighting.json').read_text(encoding='utf-8'))
        if (metadata['minecraft'], metadata['protocol'], metadata['states']) != ('26.1', 775, MAX_STATE + 1):
            raise ValueError('Lighting data does not match target protocol')
        names = ('light_properties.bin', 'light_height_flags.bin',
                 'state_light_patterns.bin', 'light_patterns.bin', 'light_face_occlusion.bin')
        data = []
        for name in names:
            value = (directory / name).read_bytes()
            if hashlib.sha256(value).hexdigest() != metadata['data_sha256'][name]:
                raise ValueError('Lighting table identity mismatch: ' + name)
            data.append(value)
        self.properties, self.heights, self.state_patterns, self.patterns, self.occlusion = data
        self.face_count = metadata['face_count']
        self.heightmap_ids = tuple(row['wire_id'] for row in metadata['heightmap_types'])
        if (any(len(value) != MAX_STATE + 1 for value in data[:3])
                or len(self.patterns) != metadata['pattern_count'] * 6
                or max(self.state_patterns) >= metadata['pattern_count']
                or max(self.patterns) >= self.face_count
                or len(self.occlusion) != (self.face_count ** 2 + 7) // 8
                or self.patterns[:6] != bytes(6)):
            raise ValueError('Malformed compact lighting data')

    def occludes(self, source, target, direction):
        """Native union of opposing face shapes; direction DOWN/UP/N/S/W/E."""
        if not source and not target:
            return False
        a = self.patterns[source * 6 + direction]
        b = self.patterns[target * 6 + (direction ^ 1)]
        index = a * self.face_count + b
        return bool(self.occlusion[index >> 3] & (1 << (index & 7)))

    def different(self, before, after):
        return (self.properties[before] != self.properties[after]
                or self.state_patterns[before] != self.state_patterns[after])


@lru_cache(maxsize=1)
def light_data():
    return LightData()
