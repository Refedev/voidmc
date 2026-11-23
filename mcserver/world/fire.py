"""Native ignition math and bounded body-only water/lava contact."""
from functools import lru_cache
from pathlib import Path
import json,math
from .experience import f32
@lru_cache(maxsize=1)
def fire_data():
    data=json.loads((Path(__file__).parents[1]/'data/fire.json').read_text(encoding='utf-8'))
    data['immune']=frozenset(data['immune']);data['is_fire']=frozenset(data['is_fire'])
    data['projectile_lightable']=frozenset(data['projectile_lightable'])
    return data
@lru_cache(maxsize=1)
def fluid_data():return (Path(__file__).parents[1]/'data/fire_fluids.bin').read_bytes()
_HEIGHTS=tuple(f32(n/9) for n in range(9))


def fluid_height(value, above):
    """Height of a nonempty shared fluid state with its neighboring level."""
    lava = value > 8
    if above and (above > 8) == lava:
        return 1.
    return _HEIGHTS[value - 8 if lava else value]


def ignition_ticks(seconds,factor=1.):
    if not math.isfinite(seconds) or not 0<=seconds<=3600:raise ValueError('fire seconds must be finite in0..3600')
    if not math.isfinite(factor) or not 0<=factor<=1024:raise ValueError('burning time must be finite in0..1024')
    return math.ceil(math.floor(f32(f32(seconds)*20.))*factor)
def body_fluids(instance,position,width,height,fluids):
    x,y,z=position;r=width/2;bottom=y+.001
    lo=(math.floor(x-r+.001),math.floor(bottom),math.floor(z-r+.001))
    hi=(math.ceil(x+r-.001),math.ceil(y+height-.001),math.ceil(z+r-.001))
    if math.prod(max(0,b-a) for a,b in zip(lo,hi))>4096:raise ValueError('fire body query exceeds4096 cells')
    flags=0;e=instance.encoder;top=e.min_y+e.height
    for by in range(max(lo[1],e.min_y),min(hi[1],top)):
        for bz in range(lo[2],hi[2]):
            for bx in range(lo[0],hi[0]):
                if abs(bx)>=30000000 or abs(bz)>=30000000:continue
                value=fluids[instance.get_block(bx,by,bz)]
                if not value:continue
                above=fluids[instance.get_block(bx,by+1,bz)] if by+1<top else 0
                if by+fluid_height(value,above)>=bottom:flags|=2 if value>8 else 1
    return flags
