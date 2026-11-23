"""26.1 XP arithmetic. No entity, IO, scheduler or registry dependencies."""
from dataclasses import dataclass
import math
import struct

ORB_VALUES=(2477,1237,617,307,149,73,37,17,7,3,1)
INT_MAX=0x7fffffff
_F=struct.Struct('>f')

def f32(value):return _F.unpack(_F.pack(value))[0]

def needed(level):
    if type(level) is not int or not 0<=level<=238609311:raise ValueError('XP level outside safe native integer range')
    return 112+9*(level-30) if level>=30 else 37+5*(level-15) if level>=15 else 7+2*level

@dataclass(frozen=True,slots=True)
class Balance:
    progress:float
    level:int
    total:int

def gain_steps(progress,level,total,points,*,budget=64):
    """Native float32 calculation; yields every bounded group of level changes.

    The generator return value is the result. Callers preparing a large grant
    can cooperate with the event loop without partially committing player XP.
    """
    if not math.isfinite(progress) or not 0<=progress<=1:raise ValueError('invalid XP progress')
    if any(type(value) is not int or not 0<=value<=INT_MAX for value in (total,points)):raise ValueError('invalid XP amount')
    if type(budget) is not int or budget<1:raise ValueError('invalid XP work budget')
    progress=f32(f32(progress)+f32(f32(points)/f32(needed(level))))
    # Java integer addition precedes Mth.clamp in the target implementation.
    total=max(0,min(INT_MAX,((total+points+0x80000000)&0xffffffff)-0x80000000))
    count=0
    while progress>=1:
        progress=f32(f32(progress-1)*f32(needed(level)));level+=1
        progress=f32(progress/f32(needed(level)));count+=1
        if count%budget==0:yield None
    return Balance(progress,level,total)

def gain(progress,level,total,points):
    if type(points) is not int or not 0<=points<=ORB_VALUES[0]:raise ValueError('synchronous XP preparation is limited to one native orb')
    steps=gain_steps(progress,level,total,points)
    try:
        while True:next(steps)
    except StopIteration as result:return result.value

def split(points,*,limit=128):
    """Native value sequence, with an explicit transaction allocation bound."""
    if type(points) is not int or not 0<=points<=INT_MAX:raise ValueError('invalid XP award')
    if type(limit) is not int or limit<0:raise ValueError('invalid orb allocation limit')
    result=[]
    for value in ORB_VALUES:
        count,points=divmod(points,value)
        if len(result)+count>limit:raise MemoryError('XP award exceeds orb transaction limit')
        result.extend([value]*count)
    return tuple(result)

def cooking_experience(count,experience,next_float):
    if type(count) is not int or not 0<=count<=INT_MAX or not math.isfinite(experience) or not 0<=experience<=INT_MAX:
        raise ValueError('invalid cooking XP credit')
    value=f32(f32(count)*f32(experience));base=math.floor(value);fraction=f32(value-base)
    if base>INT_MAX:raise MemoryError('cooking XP award exceeds native amount bound')
    return base+(1 if fraction and next_float()<fraction else 0)
