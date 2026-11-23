"""Small native bow/arrow math and bounded collision-shape ray helpers."""
from functools import lru_cache
import json,math
from pathlib import Path
from .block_ray import BlockRay
from .experience import f32
from .native_math import trig_lookup as _lookup

@lru_cache(maxsize=1)
def bow_data():
    data=json.loads((Path(__file__).parents[1]/'data/bow.json').read_text(encoding='utf-8'))
    data['ammo_items']=frozenset(data['ammo_items'])
    return data

def bow_power(ticks):
    value=f32(f32(ticks)/20)
    return min(1.,f32(f32(f32(value*value)+f32(2*value))/3))

def launch_velocity(yaw,pitch,power,movement,on_ground,rng):
    yaw=f32(f32(yaw)*f32(.017453292));pitch=f32(f32(pitch)*f32(.017453292))
    direction=(f32(-_lookup(yaw)*_lookup(pitch,True)),-_lookup(pitch),
               f32(_lookup(yaw,True)*_lookup(pitch,True)))
    length=math.sqrt(sum(v*v for v in direction));speed=f32(power*3)
    result=tuple((v/length+(rng.random()-rng.random())*.0172275)*speed for v in direction)
    return (result[0]+movement[0],result[1]+(0. if on_ground else movement[1]),result[2]+movement[2])

def arrow_rotation(velocity):
    x,y,z=velocity
    return f32(math.atan2(x,z)*57.2957763671875),f32(math.atan2(y,math.hypot(x,z))*57.2957763671875)

def arrow_damage(velocity,base,critical,rng):
    damage=math.ceil(min(2147483647.,max(0.,f32(math.sqrt(sum(v*v for v in velocity)))*f32(base))))
    if critical:damage=min(2147483647,damage+rng.randrange(damage//2+2))
    return damage

def collision_margin(ticks):return max(0.,min(f32(.3),f32(f32(ticks-2)/20)))

def entry(origin,end,box):
    """AABB.clip entry: an origin inside the box has no entering face."""
    if all(box[i]<=origin[i]<box[i+3] for i in range(3)):return None
    near,far=0.,1.
    for i in range(3):
        delta=end[i]-origin[i]
        if abs(delta)<1e-12:
            if origin[i]<box[i] or origin[i]>box[i+3]:return None
            continue
        first,last=(box[i]-origin[i])/delta,(box[i+3]-origin[i])/delta
        near=max(near,min(first,last));far=min(far,max(first,last))
        if far<near:return None
    if not 0<near<1:return None
    return tuple(a+(b-a)*near for a,b in zip(origin,end))


def crosses_water(ctx,start,end,fluids):
    """Test the moving 0.5-block arrow body against native fluid surfaces.

    Slice the broad phase into at most one block per axis. A fast diagonal
    shot therefore visits a narrow corridor, and never the whole cuboid.
    ArrowContext retains these reads for the damage transaction's final guard.
    """
    delta=tuple(b-a for a,b in zip(start,end))
    steps=max(1,math.ceil(max(map(abs,delta))))
    radius=.25-1e-7  # AABB.collidedAlongVector inflates by half-size minus epsilon.
    center=(start[0],start[1]+.25,start[2])
    finish=(end[0],end[1]+.25,end[2])
    previous=center
    for step in range(1,steps+1):
        point=finish if step==steps else tuple(center[i]+delta[i]*step/steps for i in range(3))
        ranges=[range(math.floor(min(a,b)-radius),math.floor(max(a,b)+radius)+1)
                for a,b in zip(previous,point)]
        for x in ranges[0]:
            for y in ranges[1]:
                for z in ranges[2]:
                    water=fluids[ctx.read((x,y,z))]
                    if not 1<=water<=8:continue
                    above=fluids[ctx.read((x,y+1,z))]
                    height=1. if 1<=above<=8 else f32(water/9)
                    box=(x-radius,y-radius,z-radius,x+1+radius,f32(y+height)+radius,z+1+radius)
                    if (all(box[i]<=previous[i]<box[i+3] for i in range(3))
                        or all(box[i]<=point[i]<box[i+3] for i in range(3))
                        or entry(previous,point,box) is not None):
                        return True
        previous=point
    return False


class ArrowContext:
    __slots__=('instance','expected')
    def __init__(self,instance):self.instance=instance;self.expected={}
    def inside(self,pos):return abs(pos[0])<30000000 and abs(pos[2])<30000000 and abs(pos[1])<30000000
    def read(self,pos):
        e=self.instance.encoder
        if not e.min_y<=pos[1]<e.min_y+e.height:return 0
        if not self.inside(pos):return 0
        value=self.expected.get(pos)
        if value is None:
            if len(self.expected)>=2048:raise ValueError('arrow collision read limit reached')
            self.expected[pos]=value=self.instance.get_block(*pos)
        return value
    def valid(self):return all(self.instance.get_block(*pos)==value for pos,value in self.expected.items())


class ArrowCollision:
    def __init__(self):
        self.rules=BlockRay()

    def block(self,ctx,start,end,has_chunk):
        delta=tuple(b-a for a,b in zip(start,end));length=math.sqrt(sum(v*v for v in delta))
        if length<1e-12:return None
        hit=self.rules._ray(ctx,start,tuple(v/length for v in delta),length,False,has_chunk)
        if hit is None:return None
        distance,pos,face,_=hit
        point=tuple(a+d*distance/length for a,d in zip(start,delta))
        return point,pos,face

    def actor(self,ctx,start,end,box,margin,has_chunk):
        point=entry(start,end,box)
        if point is not None or not margin:return point
        expanded=tuple(v-margin if i<3 else v+margin for i,v in enumerate(box))
        point=entry(start,end,expanded)
        if point is None:return None
        center=tuple((box[i]+box[i+3])/2 for i in range(3))
        obstruction=self.block(ctx,point,center,has_chunk)
        return entry(point,obstruction[0] if obstruction is not None else center,box)

    def embedded(self,ctx,point):
        lo=tuple(v-.06 for v in point);hi=tuple(v+.06 for v in point)
        for y in range(math.floor(lo[1])-1,math.floor(hi[1])+2):
            for z in range(math.floor(lo[2])-1,math.floor(hi[2])+2):
                for x in range(math.floor(lo[0])-1,math.floor(hi[0])+2):
                    state=ctx.read((x,y,z))
                    if not state:continue
                    for box in self.rules.data.boxes(state):
                        if all((x,y,z)[i]+box[i]<hi[i] and (x,y,z)[i]+box[i+3]>lo[i] for i in range(3)):
                            return True
        return False
