"""Native common melee arithmetic and immutable shared metadata."""
from functools import lru_cache
import json,math
from pathlib import Path
from .experience import f32
from .native_math import trig_lookup

@lru_cache(maxsize=1)
def melee_data():
    data=json.loads((Path(__file__).parents[1]/'data/melee.json').read_text(encoding='utf-8'))
    for key in ('smite_types','climbable','glide_through'):data[key]=frozenset(data[key])
    return data

def attack_charge(now,last_attack,speed,origin):
    if not math.isfinite(last_attack):return 1.
    elapsed=max(0,math.floor((now-origin)*20+1e-8)-math.floor((last_attack-origin)*20+1e-8))
    return min(1.,max(0.,f32(f32(f32(elapsed)+.5)/f32((1./speed)*20))))

def attack_damage(base,enchanted,charge,critical):
    base=f32(base);charge=f32(charge)
    bonus=f32(charge*f32(f32(enchanted)-base))
    base=f32(base*damage_scale(charge))
    if critical:base=f32(base*1.5)
    return f32(base+bonus),bonus

def damage_scale(charge):return f32(f32(.2)+f32(f32(charge*charge)*f32(.8)))

def critical_ready(fall,ground,climb,water,blind,passenger,sprint):
    return fall>0 and not (ground or climb or water or blind or passenger or sprint)

def extra_direction(yaw):
    angle=f32(f32(yaw)*f32(.017453292))
    return float(trig_lookup(angle)),-float(trig_lookup(angle,True))
