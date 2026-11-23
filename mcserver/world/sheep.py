"""Small shared sheep rules and an aggregated Bernoulli waiting distribution."""
from functools import lru_cache
import json,math
from pathlib import Path
from types import MappingProxyType

@lru_cache(maxsize=1)
def sheep_data():
    data=json.loads((Path(__file__).parents[1]/'data/sheep.json').read_bytes())
    data['edible']=frozenset(data['edible']);data['grass']=frozenset(data['grass'])
    data['dyes']={int(item):color for item,color in data['dyes'].items()}
    return data

def waiting_checks(bound,unit):
    if type(bound) is not int or bound<1 or not 0<=unit<1:raise ValueError('invalid geometric waiting inputs')
    return 0 if bound==1 else math.floor(math.log1p(-unit)/math.log1p(-1/bound))


@lru_cache(maxsize=1)
def sheep_spawn_colors():
    raw = json.loads((Path(__file__).parents[1]/'data/sheep_spawn_colors.json').read_bytes())
    if (raw['minecraft'], raw['protocol']) != ('26.1', 775):
        raise ValueError('Wrong sheep spawn color data version')
    return MappingProxyType({climate: tuple(map(tuple, rows)) for climate, rows in raw['climates'].items()})


def roll_spawn_color(rows, rng):
    draw = rng.randrange(100)
    for stop, common, bound, rare in rows:
        if draw < stop:
            return rare if bound and rng.randrange(bound) == bound - 1 else common
    raise ValueError('Malformed sheep color distribution')
