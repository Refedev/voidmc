"""Lazy native outline differences, used by item source-fluid targeting."""
from functools import lru_cache
from pathlib import Path
from struct import Struct,unpack_from
from .experience import f32

_BOX=Struct('>6f')

@lru_cache(maxsize=1)
def _data():
    raw=(Path(__file__).parents[1]/'data/outline_overrides.bin').read_bytes()
    states,shapes=unpack_from('>HH',raw)
    return raw,states,shapes

def offset(position,flag,horizontal,vertical):
    x,_,z=position
    mixed=(x*3129871+2**31)%2**32-2**31
    seed=mixed^(z*116129781)
    seed=(seed*seed*42317861+seed*11+2**63)%2**64-2**63
    seed>>=16
    dx=max(-horizontal,min(horizontal,(f32((seed&15)/15)-.5)*.5))
    dz=max(-horizontal,min(horizontal,(f32(((seed>>8)&15)/15)-.5)*.5))
    dy=(f32(((seed>>4)&15)/15)-1)*vertical if flag==2 else 0.
    return dx,dy,dz

def boxes(data,state,position):
    raw,states,shapes=_data()
    identity=unpack_from('>H',raw,4+state*2)[0]
    if not identity:
        yield from data.boxes(state)
        return
    table=4+states*2
    start=table+shapes*4+unpack_from('>I',raw,table+(identity-1)*4)[0]
    flag,horizontal,vertical,size=unpack_from('>BffH',raw,start)
    shift=offset(position,flag,horizontal,vertical) if flag else (0.,0.,0.)
    for index in range(size):
        values=_BOX.unpack_from(raw,start+11+index*_BOX.size)
        yield tuple(value+shift[axis%3] for axis,value in enumerate(values))
