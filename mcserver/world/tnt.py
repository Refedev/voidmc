"""Java 26.1 primed TNT spawn motion and solid-block physics."""
from functools import lru_cache
import json
import math
from pathlib import Path

from .experience import f32


@lru_cache(maxsize=1)
def tnt_data():
    data = json.loads((Path(__file__).parents[1]/'data/tnt.json').read_bytes())
    if (data['minecraft'],data['protocol'])!=('26.1',775):
        raise ValueError('invalid Java 26.1 TNT data')
    return data


def initial_velocity(rng):
    angle = rng.random()*f32(math.tau)
    return -math.sin(angle)*.02,f32(.2),-math.cos(angle)*.02


def move_tnt(solver, world, point, velocity, gravity, cache):
    vx,vy,vz = velocity
    delta = vx,vy-gravity,vz
    order = (1,2,0) if abs(vx)<abs(vz) else (1,0,2)
    point,clipped,on_ground,blocked = solver.clip(world,point,delta,cache,axis_order=order)
    if blocked:
        return point,(0.,0.,0.),False
    vx,vy,vz = (component*.98 if abs(component-travel)<1e-9 else 0.
                for component,travel in zip(delta,clipped))
    if on_ground:
        vx,vy,vz = vx*.7,vy*-.5,vz*.7
    return point,(vx,vy,vz),on_ground
