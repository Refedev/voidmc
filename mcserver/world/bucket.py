"""Shared, lazy Minecraft 26.1 bucket outcomes for static block states."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from .blocks import MAX_STATE


WATER_RESULT = 3
WATER_SOURCE = 1
WATERLOG = 2
LAVA_ALLOWED = 4
WATER_CONTAINER = 8


@dataclass(frozen=True, slots=True)
class BucketData:
    targets: bytes
    water_overrides: dict
    sounds: dict

    def flags(self, state):
        return (self.targets[state >> 1] >> (4 * (state & 1))) & 15


@lru_cache(maxsize=1)
def bucket_data():
    directory = Path(__file__).parents[1] / 'data'
    data = json.loads((directory / 'buckets.json').read_bytes())
    targets = (directory / 'bucket_targets.bin').read_bytes()
    if (data['minecraft'], data['protocol'], data['states']) != ('26.1', 775, MAX_STATE + 1):
        raise ValueError('bucket data does not match the protocol')
    if len(targets) != (MAX_STATE + 2) // 2 or hashlib.sha256(targets).hexdigest() != data['targets_sha256']:
        raise ValueError('invalid bucket target table')
    sounds = {key: tuple(value) for key, value in data['sounds'].items()}
    sound_keys = {key: key for key in sounds}
    overrides = {int(state): (new, sound_keys[cue]) for state, (new, cue) in data['water_overrides'].items()}
    return BucketData(targets, overrides, sounds)


def water_evaporates(instance):
    dimension = instance.server.registries.entry('minecraft:dimension_type', instance.encoder.dimension)
    attributes = dimension['value'].get('attributes', {}).get('value', {})
    return attributes.get('minecraft:gameplay/water_evaporates', {}).get('value') == 1
