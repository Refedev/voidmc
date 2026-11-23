"""Small landing policy derived from pinned 26.1 fallOn implementations."""
import math
from ..enchantments import landing_data


def supporting_block(solver,instance,position):
    """Closest real support; native ties choose the greater BlockPos (Y,Z,X)."""
    x,y,z=position;body=solver.body(position);best=None;answer=None;cache={};boxes=0
    try:
        for by in range(math.floor(y)-2,math.floor(y)+1):
            for bz in range(math.floor(body[2])-1,math.floor(body[5])+2):
                for bx in range(math.floor(body[0])-1,math.floor(body[3])+2):
                    state=solver.state(instance,bx,by,bz,cache)
                    if not state:continue
                    for a,b,c,d,e,f in solver.data.boxes(state):
                        boxes+=1
                        if boxes>solver.max_boxes:return None
                        if (-1e-7<=y-(by+e)<=1e-5 and body[3]>bx+a+1e-7 and body[0]<bx+d-1e-7
                            and body[5]>bz+c+1e-7 and body[2]<bz+f-1e-7):
                            score=((x-bx-.5)**2+(y-by-.5)**2+(z-bz-.5)**2,-by,-bz,-bx)
                            if best is None or score<best:best=score;answer=((bx,by,bz),state)
                            break
        return answer
    finally:cache.clear()


def landing_damage(data,state,distance,safe_distance,multiplier):
    block=data.block(state);policies=landing_data()['landing_policies'];kind='minecraft:fall'
    policy=policies.get(block.name)
    if block.name.endswith('_bed'):policy=policies['bed']
    if block.name=='pointed_dripstone':
        props=block.properties(state)
        if props['vertical_direction']=='up' and props['thickness']=='tip':policy=policies['pointed_dripstone_tip_up']
    if policy:
        distance=distance*policy.get('distance_scale',1.)+policy.get('distance_add',0.)
        multiplier*=policy.get('multiplier',1.)
        kind=policy.get('damage_type',kind)
    return max(0,math.floor((distance+1e-6-safe_distance)*multiplier)),kind
