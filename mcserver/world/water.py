"""Bounded local water plans over compact block storage, separate from scheduling.

26.1 state IDs/properties/shapes come from interaction_data. Water and the
optional lava rules share the bounded flow geometry and downhill search.
"""
from collections import deque
from functools import lru_cache

from ..interaction_data import interaction_data
from ..gamerules import world_game_rule
from ..game_data import game_data
from ..modules.block_rules import BlockInteractionRules,BlockPlan,_Context,offset,FACES

HORIZONTAL=(2,3,4,5)
_AQUATIC=frozenset(('kelp','kelp_plant','seagrass','tall_seagrass','bubble_column'))
_WASHABLE_SHORE_PLANTS=frozenset(('lily_pad','firefly_bush','blue_orchid'))


@lru_cache(maxsize=1024)
def _wall_open(source,target,face):
    data=interaction_data()
    if data.supports(source,face) or data.supports(target,face^1):return False
    # Test the union of the two boundary faces. Opposite half-slabs can close
    # a passage even when neither face alone covers the entire square.
    rectangles=[];axis=1 if face<2 else (2 if face<4 else 0)
    others=tuple(i for i in range(3) if i!=axis)
    for state,side in ((source,face),(target,face^1)):
        boundary=1. if side&1 else 0.
        for box in data.boxes(state):
            if abs(box[axis+(3 if side&1 else 0)]-boundary)>1e-7:continue
            a,b=others
            rect=(max(0.,box[a]),max(0.,box[b]),min(1.,box[a+3]),min(1.,box[b+3]))
            if rect[0]<rect[2] and rect[1]<rect[3]:rectangles.append(rect)
    if not rectangles:return True
    edges=sorted({0.,1.,*(v for a,_,b,_ in rectangles for v in (a,b))})
    for start,end in zip(edges,edges[1:]):
        if end-start<1e-8:continue
        middle=(start+end)/2
        intervals=sorted((b,d) for a,b,c,d in rectangles if a<=middle<=c)
        covered=0.
        for low,high in intervals:
            if low>covered+1e-7:return True
            covered=max(covered,high)
        if covered<1-1e-7:return True
    return False


def liquid_amount(level):
    return 8 if level >= 8 else 8 - level


class _FlowGeometry:
    def can_convert(self, instance):
        return world_game_rule(instance, self.conversion_rule, self.source_conversion)

    def _pass(self,ctx,position,face):
        target=offset(position,FACES[face])
        return ctx.inside(target) and _wall_open(ctx.read(position),ctx.read(target),face)

    def _source_neighbors(self,ctx,position):
        return sum(self.level(ctx.read(offset(position,FACES[face])))==0 and self._pass(ctx,position,face)
                   for face in HORIZONTAL)

    def _new_level(self,ctx,position,decay=1):
        amount=sources=0
        for face in HORIZONTAL:
            target=offset(position,FACES[face]);level=self.level(ctx.read(target))
            if level is not None and self._pass(ctx,position,face):
                amount=max(amount,liquid_amount(level));sources+=level==0
        if sources>=2 and self.can_convert(ctx.instance):
            base=ctx.read(offset(position,FACES[0]))
            if self.basic.solid(base) or self.level(base)==0:return 0
        above=offset(position,FACES[1])
        if self.level(ctx.read(above)) is not None and self._pass(ctx,position,1):return 8
        return 8-amount+decay if amount>decay else None

    def _slope(self,ctx,start,from_face,limit):
        queue=deque(((start,0,from_face),));seen={start}
        while queue:
            position,distance,previous=queue.popleft()
            if self._hole(ctx,position):return distance
            if distance>=limit:continue
            for face in HORIZONTAL:
                if face==previous:continue
                target=offset(position,FACES[face])
                if target in seen or not ctx.inside(target):continue
                state=ctx.read(target)
                if self.level(state)==0 or not self._host(state,1) or not self._pass(ctx,position,face):continue
                seen.add(target);queue.append((target,distance+1,face^1))
        return 1000


class WaterRules(_FlowGeometry):
    conversion_rule = 'water_source_conversion'

    def __init__(self,*,source_conversion=True,slope_limit=4):
        if type(slope_limit) is not int or not 0<=slope_limit<=4:raise ValueError('slope_limit must be 0..4')
        self.data=interaction_data();self.basic=game_data();self.blocks=BlockInteractionRules()
        self.water=self.data.by_name['water'];self.source_conversion=bool(source_conversion);self.slope_limit=slope_limit

    def level(self,state):
        if self.water.minimum<=state<=self.water.maximum:return self.water.properties(state)['level']
        block=self.data.block(state)
        if block.name in _AQUATIC or (block.has('waterlogged') and block.properties(state)['waterlogged']):return 0
        return None

    def _host(self,state,level):
        current=self.level(state)
        if current is not None:return True
        block=self.data.block(state)
        if block.has('waterlogged'):
            return level==0 and not (self.blocks.slab(block) and block.properties(state)['type']=='double')
        if block.name in ('lava','powder_snow','fire','soul_fire'):return False
        return self.basic.replaceable(state) or block.name in self.blocks.crops.washable or block.name in _WASHABLE_SHORE_PLANTS or block.name in ('torch','wall_torch','soul_torch','soul_wall_torch',
            'redstone_torch','redstone_wall_torch','redstone_wire','rail','powered_rail','detector_rail','activator_rail')

    def _state(self,old,level):
        block=self.data.block(old)
        if block.has('waterlogged'):
            return block.state(old,waterlogged=True) if level==0 else old
        return self.water.state(level=level)

    def _hole(self,ctx,position):
        below=offset(position,FACES[0])
        # The dimension floor is an outlet, not an artificial water basin.
        if below[1]<ctx.instance.encoder.min_y:return True
        state=ctx.read(below);level=self.level(state)
        return self._pass(ctx,position,0) and level!=0 and self._host(state,8)

    def plan(self,instance,position):
        ctx=_Context(instance);plan=BlockPlan(ctx,'water',(position,))
        if not ctx.inside(position):return plan
        old=ctx.read(position);level=self.level(old)
        if level is None:return plan
        if self.water.minimum<=old<=self.water.maximum and level!=0:
            level=self._new_level(ctx,position)
            ctx.put(position,0 if level is None else self.water.state(level=level))
            if level is None:return self.blocks.finish(plan)
        below=offset(position,FACES[0]);hole=self._hole(ctx,position)
        if hole:
            if ctx.inside(below):
                state=ctx.read(below);new_level=self._new_level(ctx,below)
                if new_level is not None and self._host(state,new_level):
                    ctx.put(below,self._state(state,new_level))
            if self._source_neighbors(ctx,position)<3:return self.blocks.finish(plan)
        if liquid_amount(level)==1:return self.blocks.finish(plan)
        candidates=[]
        for face in HORIZONTAL:
            target=offset(position,FACES[face])
            if not ctx.inside(target):continue
            state=ctx.read(target)
            if self.level(state)==0 or not self._pass(ctx,position,face):continue
            new_level=self._new_level(ctx,target)
            if new_level is None or not self._host(state,new_level):continue
            candidates.append((self._slope(ctx,target,face^1,self.slope_limit),target,self._state(state,new_level)))
        if candidates:
            distance=min(value[0] for value in candidates)
            for slope,target,state in candidates:
                if slope==distance:ctx.put(target,state)
        return self.blocks.finish(plan)
