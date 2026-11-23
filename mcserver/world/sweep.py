from functools import lru_cache
from pathlib import Path
import json
from .experience import f32
@lru_cache(maxsize=1)
def sweep_data():
    data=json.loads((Path(__file__).parents[1]/'data/sweep.json').read_text(encoding='utf-8'))
    data['swords']=frozenset(data['swords']);return data
def sweep_ready(strong,critical,sprinting,ground,movement,speed,sword):
    return strong and not critical and not sprinting and ground and movement[0]**2+movement[2]**2<(f32(speed)*2.5)**2 and sword
def sweeping_ratio(level):return f32(level/(level+1)) if level else 0.
def sweep_base(scaled,level):return f32(1.+f32(sweeping_ratio(level)*scaled))
