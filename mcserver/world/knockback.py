"""Native LivingEntity.knockback arithmetic, independent of movement or IO."""
from functools import lru_cache
import json,math
from pathlib import Path

@lru_cache(maxsize=1)
def knockback_data():
    data=json.loads((Path(__file__).parents[1]/'data/knockback.json').read_text(encoding='utf-8'))
    data['gear']={int(k):tuple((mask,value) for mask,value in rows) for k,rows in data['gear'].items()}
    data['no_knockback']=frozenset(data['no_knockback']);data['projectiles']=frozenset(data['projectiles'])
    return data

def knockback(velocity,source_direction,strength,on_ground,resistance,rng):
    """source_direction points toward the source, as in the native method."""
    strength*=1-resistance
    if strength<=0:return velocity
    dx,dz=source_direction
    attempts=0
    while dx*dx+dz*dz<9.999999747378752e-6:
        if attempts>=64:raise ValueError('random source failed to produce a knockback direction')
        dx=(rng.random()-rng.random())*.01;dz=(rng.random()-rng.random())*.01
        attempts+=1
    length=math.sqrt(dx*dx+dz*dz);vx,vy,vz=velocity
    return (vx/2-dx/length*strength,min(.4,vy/2+strength) if on_ground else vy,vz/2-dz/length*strength)
