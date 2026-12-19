"""Shared26.1 zombie spawn predicates/biomes and native sampled sky-darkening."""
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from types import MappingProxyType


def monster_light_limits(world):
    """Read the monster light bounds sent to clients for this dimension."""
    node = world.server.registries.entry('minecraft:dimension_type', world.encoder.dimension)['value']
    light = node['monster_spawn_light_level']['value']
    if isinstance(light, int):
        low = high = light
    elif light['type']['value'] == 'minecraft:uniform':
        low = light['min_inclusive']['value']
        high = light['max_inclusive']['value']
    else:
        raise ValueError('unsupported native monster light provider')
    limit = node['monster_spawn_block_light_limit']['value']
    if not 0 <= low <= high <= 15 or not 0 <= limit <= 15:
        raise ValueError('invalid monster light rule')
    return limit, low, high


def monster_light_roll(sky, block, rng, limit, low, high):
    """Monster.isDarkEnoughToSpawn, keeping one roll across cancellable callbacks."""
    if sky > rng.randrange(32) or block > limit:
        return None
    return rng.randint(low, high)


def monster_brightness(world, sky, block):
    weather = getattr(world.server, '_weather', None)
    if weather is not None and weather.snapshot(world).thundering:
        darken = 10
    else:
        darken = spawning_data().sky_darken(world.time_snapshot()[0])
    return max(block, sky - darken)


class SpawningData:
    __slots__=('flags','sky','biomes')
    def __init__(self):
        directory=Path(__file__).parents[1]/'data'
        data=json.loads((directory/'spawning.json').read_text(encoding='utf-8'))
        if (data['minecraft'],data['protocol'],data['states'])!=('26.1',775,29873):raise ValueError('Wrong spawn data version')
        self.flags=(directory/'zombie_spawn.bin').read_bytes();self.sky=(directory/'sky_darken.bin').read_bytes()
        if len(self.flags)!=29873 or len(self.sky)!=data['sky_period'] or len(self.sky)!=24000:
            raise ValueError('Malformed compact spawn table')
        if hashlib.sha256(self.flags).hexdigest()!=data['flags_sha256'] or hashlib.sha256(self.sky).hexdigest()!=data['sky_darken_sha256']:
            raise ValueError('Spawn table identity mismatch')
        self.biomes=MappingProxyType({name:tuple(row) for name,row in data['biomes'].items()})

    def sky_darken(self,ticks):
        if type(ticks) is not int:raise ValueError('integer clock ticks required')
        return self.sky[ticks%len(self.sky)]

    def dark_enough(self,sky,block,*,ticks,random_source,block_limit=0,light_min=0,light_max=7):
        threshold = monster_light_roll(sky, block, random_source, block_limit, light_min, light_max)
        return threshold is not None and max(block, sky - self.sky_darken(ticks)) <= threshold


@lru_cache(maxsize=1)
def spawning_data():return SpawningData()
