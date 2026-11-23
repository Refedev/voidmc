"""Pinned death reward/drop arithmetic; no simulation, disk persistence or tick."""
from functools import lru_cache
import json
import math
from pathlib import Path
import struct


def f32(value):return struct.unpack('>f',struct.pack('>f',value))[0]


@lru_cache(maxsize=1)
def death_data():
    data=json.loads((Path(__file__).parents[1]/'data/death.json').read_text(encoding='utf-8'))
    data['eye_heights']={name:f32(v) for name,v in data['eye_heights'].items()}
    return data


def reward(level):
    if type(level) is not int or not 0<=level<=0x7fffffff:raise ValueError('invalid XP level')
    data=death_data();raw=((level*data['xp_scale']+0x80000000)&0xffffffff)-0x80000000
    # Native award creates no orbs for a negative overflowed reward.
    return max(0,min(raw,data['xp_cap']))


def scatter(rng):
    data=death_data()
    speed=f32(f32(rng.randrange(1<<24)/(1<<24))*data['scatter_speed'])
    angle=f32(f32(rng.randrange(1<<24)/(1<<24))*data['angle_tau'])
    return f32(-f32(math.sin(angle))*speed),data['scatter_y'],f32(f32(math.cos(angle))*speed)


def payload_cost(specs,values):
    """Bound the serialized stack + six-double spec budget, not Python RSS."""
    def varsize(value):return max(1,(value.bit_length()+6)//7)
    total=32+4*len(values)
    for stack,position,velocity in specs:
        total+=48+varsize(stack.count)+varsize(stack.item_id)+2
        total+=sum(varsize(kind)+len(payload) for kind,payload in stack.components)
    return total
