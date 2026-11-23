"""Shared, optional 26.1 model fields and a compact sheep dye-mixing table."""
from functools import lru_cache
import json
from pathlib import Path
from types import MappingProxyType


class FarmVariantData:
    __slots__ = ('fields', 'biomes', 'mix')

    def __init__(self):
        raw = json.loads((Path(__file__).parents[1]/'data/farm_variants.json').read_bytes())
        if (raw['minecraft'], raw['protocol']) != ('26.1', 775):
            raise ValueError('Farm variant data does not match the protocol')
        self.fields = MappingProxyType({kind: (row['key'], row['serializer'], row['registry'])
                                        for kind, row in raw['fields'].items()})
        self.biomes = MappingProxyType({biome: variant for variant, members in raw['biomes'].items() for biome in members})
        self.mix = bytes.fromhex(raw['sheep_mix'])
        if len(self.mix) != 256 or any(color >= 16 and color != 255 for color in self.mix):
            raise ValueError('Malformed sheep color table')

    def offspring_color(self, first, second, rng):
        mixed = self.mix[first*16+second]
        if mixed != 255:
            return mixed
        return first if rng.randrange(2) else second


@lru_cache(maxsize=1)
def farm_variant_data():
    return FarmVariantData()
