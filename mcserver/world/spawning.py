"""Shared26.1 zombie spawn predicates/biomes and native sampled sky-darkening."""
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from types import MappingProxyType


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
        if sky>random_source.randrange(32):return False
        if block_limit<15 and block>block_limit:return False
        return max(block,sky-self.sky_darken(ticks))<=random_source.randint(light_min,light_max)


@lru_cache(maxsize=1)
def spawning_data():return SpawningData()
