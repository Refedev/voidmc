"""Bounded block ray queries shared by projectiles and interaction policies."""
import math

from ..game_data import game_data
from ..interaction_data import interaction_data


class BlockRay:
    __slots__ = ('data', 'basic', 'lava')

    def __init__(self):
        self.data, self.basic = interaction_data(), game_data()
        self.lava = self.data.by_name['lava'].default

    def water_fluid(self, state):
        lava = self.data.by_name['lava']
        return self.basic.fluid(state) and not lava.minimum <= state <= lava.maximum

    def still_water(self, state):
        water = self.data.by_name['water']
        return self.water_fluid(state) and not water.minimum < state <= water.maximum

    @staticmethod
    def _ray_box(origin,direction,pos,box,reach):
        near,far,face=0.,reach,None
        low_faces=(4,0,2);high_faces=(5,1,3)
        for axis in range(3):
            lo,hi=pos[axis]+box[axis],pos[axis]+box[axis+3]
            velocity=direction[axis]
            if abs(velocity)<1e-12:
                if origin[axis]<lo or origin[axis]>hi:return None
                continue
            a,b=(lo-origin[axis])/velocity,(hi-origin[axis])/velocity
            side=low_faces[axis]
            if a>b:a,b=b,a;side=high_faces[axis]
            if a>near:near,face=a,side
            far=min(far,b)
            if far<near-1e-9:return None
        if far<0 or near>reach:return None
        if face is None:
            axis=max(range(3),key=lambda i:abs(direction[i]))
            face=low_faces[axis] if direction[axis]>=0 else high_faces[axis]
        return near,face

    def _ray(self,ctx,origin,direction,reach,pickup,has_chunk,*,outline=None,source_only=False):
        cell=[math.floor(value) for value in origin]
        step=[1 if v>0 else -1 for v in direction]
        delta=[abs(1/v) if abs(v)>1e-12 else math.inf for v in direction]
        next_t=[((cell[i]+(1 if step[i]>0 else 0)-origin[i])/direction[i]) if abs(direction[i])>1e-12 else math.inf for i in range(3)]
        entered=0.
        # 26.1 static collision boxes extend at most one cell beyond their owner.
        # Include that fringe (fences, walls, moving-part shapes), not just the
        # current voxel, so a ray cannot pass over a neighbour's overhang.
        for _ in range(64):
            if entered>reach:
                if not source_only:return None
                end=tuple(math.floor(a+b*reach) for a,b in zip(origin,direction))
                axis=max(range(3),key=lambda i:abs(direction[i]))
                face=(4,0,2)[axis]+int(direction[axis]<0)
                return reach,end,face,False
            current=tuple(cell)
            if not ctx.inside(current) or not has_chunk(cell[0]//16,cell[2]//16):return None
            end=min(min(next_t),reach)
            hit=None
            for dy in (-1,0,1):
                for dz in (-1,0,1):
                    for dx in (-1,0,1):
                        pos=(cell[0]+dx,cell[1]+dy,cell[2]+dz)
                        state=ctx.read(pos)
                        if not state:continue
                        candidates=[]
                        if pickup:
                            block=self.data.block(state);props=block.properties(state)
                            source=(self.still_water(state) or state==self.lava) if source_only else (
                                (block.name in ('water','lava') and props['level']==0)
                                or props.get('waterlogged',False) or block.name=='powder_snow')
                            if source:
                                above_pos=pos[0],pos[1]+1,pos[2]
                                height=1.
                                if source_only:
                                    above=ctx.read(above_pos)
                                    same=self.water_fluid(above) if state!=self.lava else (
                                        self.basic.fluid(above) and not self.water_fluid(above))
                                    if not same:height=8/9
                                elif block.name in ('water','lava') and not self.basic.fluid(ctx.read(above_pos)):height=8/9
                                candidates.append(((0.,0.,0.,1.,height,1.),True))
                        shapes=self.data.boxes(state) if outline is None else outline(self.data,state,pos)
                        candidates.extend((box,False) for box in shapes)
                        for box,is_source in candidates:
                            result=self._ray_box(origin,direction,pos,box,reach)
                            if result is None:continue
                            distance,face=result
                            if distance<entered-1e-8 or distance>end+1e-8:continue
                            if (hit is None or distance<hit[0]-1e-9 or
                                (abs(distance-hit[0])<1e-9 and is_source!=source_only and is_source!=hit[3])):
                                hit=(distance,pos,face,is_source)
            if hit is not None:return hit
            axis=min(range(3),key=next_t.__getitem__)
            entered=next_t[axis];cell[axis]+=step[axis];next_t[axis]+=delta[axis]
        return None
