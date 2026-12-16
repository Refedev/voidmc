"""Compact 26.1 bed and anchor geometry and world-clock rules."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path

from ..interaction_data import interaction_data
from .experience import f32
from .item_physics import ItemPhysics
from .native_math import trig_lookup


_DATA = Path(__file__).parents[1]/'data'
_DIRECTIONS = ('north','east','south','west')
_STEPS = ((0,-1),(1,0),(0,1),(-1,0))


def above(position):
    x,y,z = position
    return x,y+1,z


def sleepers_needed(players,percent):
    return max(1,math.ceil(f32(f32(players*percent)/100)))


def look_at_bed(head,position):
    dx,dz = head[0]+.5-position[0],head[2]+.5-position[2]
    yaw = math.atan2(dz,dx)*57.2957763671875-90.
    return f32((yaw+180)%360-180),0.


@dataclass(frozen=True,slots=True)
class Bed:
    head: tuple
    foot: tuple
    facing: str
    head_state: int
    foot_state: int
    occupied: bool

    @property
    def position(self):
        x,y,z = self.head
        return x+.5,y+.6875,z+.5

    def reachable(self,point):
        x,y,z = point
        return any(abs(x-a-.5)<=3 and abs(y-b)<=2 and abs(z-c-.5)<=3
                   for a,b,c in (self.head,self.foot))


class SleepRules:
    __slots__ = ('data','blocks','flags','offsets','body','period','dawn','dark_start','dark_end')

    def __init__(self):
        self.data = json.loads((_DATA/'sleep.json').read_bytes())
        self.flags = (_DATA/'sleep_flags.bin').read_bytes()
        if ((self.data['minecraft'],self.data['protocol']) != ('26.1',775)
            or len(self.flags) != 14937 or hashlib.sha256(self.flags).hexdigest() != self.data['flags_sha256']):
            raise ValueError('bed data does not match Java 26.1')
        self.blocks = interaction_data()
        self.body = ItemPhysics(*(f32(v) for v in self.data['dimensions']))
        self.offsets = {(facing,side):(tuple(map(tuple,around)),tuple(map(tuple,top)))
                        for facing,side,around,top in self.data['offsets']}
        self.period,self.dawn = self.data['period'],self.data['dawn']
        self.dark_start,self.dark_end = self.data['dark']

    def state_flags(self,state):
        return (self.flags[state>>1]>>(4*(state&1)))&15

    def is_bed(self,state):
        return self.blocks.block(state).name.endswith('_bed')

    def bed_at(self,world,position):
        state = world.get_block(*position)
        block = self.blocks.block(state)
        if not block.name.endswith('_bed'):
            return None
        props = block.properties(state)
        x,y,z = position
        dx,dz = _STEPS[_DIRECTIONS.index(props['facing'])]
        if props['part']=='head':
            head,foot = position,(x-dx,y,z-dz)
            own,other = state,world.get_block(*foot)
        else:
            head,foot = (x+dx,y,z+dz),position
            own,other = world.get_block(*head),state
        if not (block.minimum <= own <= block.maximum and block.minimum <= other <= block.maximum):
            return None
        a,b = block.properties(own),block.properties(other)
        if a['part']!='head' or b['part']!='foot' or a['facing']!=b['facing']:
            return None
        return Bed(head,foot,a['facing'],own,other,a['occupied'] or b['occupied'])

    def blocked(self,world,bed):
        return any(self.state_flags(world.get_block(*above(p)))&1 for p in (bed.head,bed.foot))

    def dark(self,ticks):
        return self.dark_start <= ticks%self.period < self.dark_end

    def next_dawn(self,ticks):
        return ticks + ((self.dawn-ticks)%self.period or self.period)

    def _floor(self,state):
        if self.state_flags(state)&8:
            return None
        block = self.blocks.block(state)
        if block.name.endswith('_trapdoor') and block.properties(state)['open']:
            return None
        return max((box[4] for box in self.blocks.boxes(state)),default=None)

    def _stand(self,world,x,y,z,cache,safe,*,size=None):
        read = self.body.state
        current = read(world,x,y,z,cache)
        if safe and self.state_flags(current)&2:
            return None
        height = self._floor(current)
        if height is None:
            lower = self._floor(read(world,x,y-1,z,cache))
            if lower is None or lower < 1.:
                return None
            height = lower-1.
        if height >= 1. or self.state_flags(current)&4 or self.state_flags(read(world,x,y+1,z,cache))&4:
            return None
        if safe and height<=0 and self.state_flags(read(world,x,y-1,z,cache))&2:
            return None
        width,body_height = (self.body.width,self.body.height) if size is None else size
        r = width/2
        point = x+.5,y+height,z+.5
        enc = world.encoder
        if not enc.min_y <= point[1] < enc.min_y+enc.height or max(abs(point[0]),abs(point[2]))+r>=30000000:
            return None
        a,b,c = point
        if size is not None and b+body_height > enc.min_y+enc.height:
            return None
        body = a-r,b,c-r,a+r,b+body_height,c+r
        return point if self.body.clear(world,body,cache) else None

    def anchor_works(self,world):
        return world.encoder.dimension in self.data['anchor_worlds']

    def stand_at_anchor(self,world,position):
        x,y,z = position
        cache = {}
        for safe in (True,False):
            for dx,dy,dz in self.data['anchor_offsets']:
                point = self._stand(world,x+dx,y+dy,z+dz,cache,safe)
                if point is not None:
                    return point
        return None

    def stand_up(self,world,bed,yaw):
        index = _DIRECTIONS.index(bed.facing)
        side = (index+1)%4
        sx,sz = _STEPS[side]
        angle = f32(f32(yaw)*f32(math.pi/180))
        if sx*-trig_lookup(angle)+sz*trig_lookup(angle,True)>0:
            side = (side+2)%4
        around,top = self.offsets[bed.facing,_DIRECTIONS[side]]
        x,y,z = bed.head
        cache = {}
        bunk = self.is_bed(self.body.state(world,x,y-1,z,cache))
        levels = ((y,around),(y-1,around),(y,top)) if bunk else ((y,around+top),)
        for safe in (True,False):
            for level,offsets in levels:
                for dx,dz in offsets:
                    point = self._stand(world,x+dx,level,z+dz,cache,safe)
                    if point is not None:
                        return point
        return None


@lru_cache(maxsize=1)
def sleep_rules():
    return SleepRules()
