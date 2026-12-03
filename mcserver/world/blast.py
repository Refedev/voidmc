"""Finite Java 26.1 blast rays and collider exposure."""
from array import array
import asyncio
from functools import lru_cache
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import time

from .block_ray import BlockRay
from .experience import f32


_UNKNOWN = 65535
_STEP = f32(.3)
_LOSS = f32(.22500001)


@lru_cache(maxsize=1)
def blast_data():
    directory = Path(__file__).parents[1] / 'data'
    data = json.loads((directory / 'creeper_blast.json').read_bytes())
    flags = (directory / 'blast_resistance.bin').read_bytes()
    if ((data['minecraft'], data['protocol'], len(flags)) != ('26.1', 775, 29873)
            or hashlib.sha256(flags).hexdigest() != data['resistance_sha256']):
        raise ValueError('invalid Java 26.1 explosion data')
    attenuation = tuple(f32(value) for value in data['attenuation'])
    return data, flags, attenuation


@lru_cache(maxsize=1)
def _rays():
    axes = tuple(f32(f32(f32(i/15)*2)-1) for i in range(16))
    values = array('d')
    for x, dx in enumerate(axes):
        for y, dy in enumerate(axes):
            for z, dz in enumerate(axes):
                if x in (0, 15) or y in (0, 15) or z in (0, 15):
                    length = math.sqrt(dx*dx+dy*dy+dz*dz)
                    values.extend((dx/length*_STEP, dy/length*_STEP, dz/length*_STEP))
    return values


class BlastScene:
    """Packed, scratch block reads bounded by the blast size."""
    __slots__ = ('world', 'encoder', 'generator', 'origin', 'side', 'cells', 'invalid')

    def __init__(self, world, center, radius):
        self.world, self.encoder, self.generator = world, world.encoder, world.generator
        reach = math.ceil(radius*2)+3
        self.origin = tuple(math.floor(value)-reach for value in center)
        self.side = reach*2+1
        self.cells = array('H', (_UNKNOWN,)) * self.side**3
        self.invalid = False

    def changed(self, world, cx, cz):
        if world is self.world:
            x, _, z = self.origin
            if (cx is None or (x//16 <= cx <= (x+self.side-1)//16
                    and z//16 <= cz <= (z+self.side-1)//16)):
                self.invalid = True

    def valid(self):
        return not self.invalid and self.world.encoder is self.encoder and self.world.generator is self.generator

    def inside(self, xyz):
        x, y, z = xyz
        return abs(x) < 30000000 and abs(z) < 30000000 and self.encoder.min_y <= y < self.encoder.min_y+self.encoder.height

    def index(self, xyz):
        x, y, z = xyz
        ox, oy, oz = self.origin
        side = self.side
        x, y, z = x-ox, y-oy, z-oz
        if 0 <= x < side and 0 <= y < side and 0 <= z < side:
            return (x*side+y)*side+z
        return -1

    def read(self, position, index=None):
        if index is None:
            index = self.index(position)
        if index < 0:
            return self.world.get_block(*position) if self.inside(position) else 0
        state = self.cells[index]
        if state == _UNKNOWN:
            state = self.world.get_block(*position) if self.inside(position) else 0
            self.cells[index] = state
        return state


async def affected(scene, center, radius, rng, *, work_seconds=.002, max_blocks=2048):
    """Return native affected-position count and a bounded map of affected blocks."""
    _, flags, attenuation = blast_data()
    selected = bytearray((len(scene.cells)+7)//8)
    directions = iter(_rays())
    blocks = {}
    count = 0
    deadline = time.perf_counter()+work_seconds
    for dx,dy,dz in zip(directions, directions, directions, strict=True):
        if time.perf_counter() >= deadline:
            await asyncio.sleep(0)
            if not scene.valid():
                return None
            deadline = time.perf_counter()+work_seconds
        power = f32(radius*f32(f32(.7)+f32(rng.randrange(1 << 24)/(1 << 24)*f32(.6))))
        x,y,z = center
        previous = None
        while power > 0:
            pos = math.floor(x), math.floor(y), math.floor(z)
            if pos != previous:
                if not scene.inside(pos):
                    break
                index = scene.index(pos)
                if index < 0:
                    raise RuntimeError('blast ray exceeded its geometric bound')
                state = scene.read(pos, index)
                if state >= len(flags):
                    break
                cost = attenuation[flags[state]]
                previous = pos
            if cost:
                power = f32(power-cost)
            if power > 0:
                bit = 1 << (index & 7)
                if not selected[index >> 3] & bit:
                    selected[index >> 3] |= bit
                    count += 1
                    if cost:
                        if len(blocks) >= max_blocks:
                            raise MemoryError('explosion block budget reached')
                        blocks[pos] = state
            x += dx
            y += dy
            z += dz
            power = f32(power-_LOSS)
    return count, blocks


def _fractions(step):
    value = 0.
    while value <= 1.:
        yield value
        value += step


def _clear_ray(scene, shapes, start, end):
    vector = tuple(b-a for a,b in zip(start,end))
    if sum(axis*axis for axis in vector)<1e-7:
        return True
    walker = tuple(a-d*1e-7 for a,d in zip(start,vector))
    direction = tuple(d*(1+2e-7) for d in vector)
    cell = [math.floor(v) for v in walker]
    step = tuple(1 if v > 0 else -1 for v in direction)
    delta = tuple(abs(1/v) if v else math.inf for v in direction)
    distances = [(cell[i]+(step[i]>0)-walker[i])/v if v else math.inf for i,v in enumerate(direction)]
    inner = tuple(a+d*.001 for a,d in zip(start,vector))
    for _ in range(64):
        pos = tuple(cell)
        state = scene.read(pos)
        for box in shapes.boxes(state):
            hit = BlockRay._ray_box(start,vector,pos,box,1.)
            if (hit is not None and (0 < hit[0] < 1 or (hit[0]==0 and
                    all(box[i]<=inner[i]-pos[i]<box[i+3] for i in range(3))))):
                return False
        axis = min(range(3), key=distances.__getitem__)
        if distances[axis] > 1:
            break
        cell[axis] += step[axis]
        distances[axis] += delta[axis]
    return True


async def exposure(scene, shapes, center, box, *, work_seconds=.002):
    """Fraction of the native sample grid with a clear path to the center."""
    spans = tuple(box[i+3]-box[i] for i in range(3))
    steps = tuple(1/(span*2+1) for span in spans)
    offsets = tuple((1-math.floor(1/step)*step)/2 if i!=1 else 0. for i,step in enumerate(steps))
    axes = tuple(tuple(box[i]+span*t+offsets[i] for t in _fractions(steps[i])) for i,span in enumerate(spans))
    clear = 0
    deadline = time.perf_counter()+work_seconds
    for start in product(*axes):
        if time.perf_counter()>=deadline:
            await asyncio.sleep(0)
            if not scene.valid():
                return None
            deadline = time.perf_counter()+work_seconds
        clear += _clear_ray(scene,shapes,start,center)
    return f32(clear / math.prod(map(len, axes)))


def impact(center, radius, feet, eye_height, seen):
    """Return native pre-armor damage and the explosion packet's impulse."""
    diameter = 2*radius
    dx,dy,dz = (b-a for a,b in zip(center,feet))
    distance = math.sqrt(dx*dx+dy*dy+dz*dz)/diameter
    if distance > 1.:
        return None
    force = (1-distance)*seen
    damage = f32((force*force+force)/2*7*diameter+1)
    dy += eye_height
    length = math.sqrt(dx*dx+dy*dy+dz*dz)
    vector = (0.,0.,0.) if length < 1e-5 else (dx/length*force,dy/length*force,dz/length*force)
    return damage, vector
