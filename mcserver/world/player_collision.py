"""Bounded client-motion validation over shared native block shapes."""
import math
import struct
from .item_physics import ItemPhysics


class PlayerCollision(ItemPhysics):
    __slots__=('max_cells','max_boxes')

    def __init__(self,width,height,*,max_cells=2048,max_boxes=512):
        width,height=(struct.unpack('>f',struct.pack('>f',v))[0] for v in (width,height))
        super().__init__(width,height)
        self.max_cells,self.max_boxes=max_cells,max_boxes

    def body(self,position):
        x,y,z=position;r=self.width/2
        return (x-r,y,z-r,x+r,y+self.height,z+r)

    def check(self,instance,previous,target,cache):
        """Return accepted, actual support, and reason; never allocate per voxel.

        Y then the larger horizontal component follows native axisStepOrder.
        Client-reported step/jump rises are tested as part of that same sweep.
        A player enclosed by an edit may leave old shapes, but may not enter a
        new shape. Obstacles and reads are bounded before scanning the world.
        """
        body=self.body(previous);end=self.body(target)
        bounds=[(math.floor(min(body[i],end[i]))-1,math.floor(max(body[i+3],end[i+3]))+1) for i in range(3)]
        if math.prod(hi-lo+1 for lo,hi in bounds)>self.max_cells:return False,False,'cells'
        boxes=[]
        for box in self.moving_boxes(instance, bounds):
            if len(boxes)>=self.max_boxes:return False,False,'boxes'
            boxes.append(box)
        for y in range(bounds[1][0],bounds[1][1]+1):
            for z in range(bounds[2][0],bounds[2][1]+1):
                for x in range(bounds[0][0],bounds[0][1]+1):
                    state=self.state(instance,x,y,z,cache)
                    if not state:continue
                    for a,b,c,d,e,f in self.data.boxes(state):
                        if len(boxes)>=self.max_boxes:return False,False,'boxes'
                        boxes.append((x+a,y+b,z+c,x+d,y+e,z+f))
        old=[box for box in boxes if self.overlaps(body,box)]
        # Existing penetration is never expanded into a new block.
        if any(self.overlaps(end,box) and box not in old for box in boxes):return False,False,'collision'
        delta=tuple(b-a for a,b in zip(previous,target));clipped=list(delta);moving=list(body)
        order=(1,2,0) if abs(delta[0])<abs(delta[2]) else (1,0,2)
        for axis in order:
            others=tuple(i for i in range(3) if i!=axis);distance=clipped[axis]
            for box in boxes:
                if box in old:continue
                if any(moving[i+3]<=box[i]+1e-7 or moving[i]>=box[i+3]-1e-7 for i in others):continue
                if distance>0 and moving[axis+3]<=box[axis]+1e-7:
                    distance=min(distance,max(0.,box[axis]-moving[axis+3]))
                elif distance<0 and moving[axis]>=box[axis+3]-1e-7:
                    distance=max(distance,min(0.,box[axis+3]-moving[axis]))
            clipped[axis]=distance;moving[axis]+=distance;moving[axis+3]+=distance
        if any(abs(a-b)>1e-6 for a,b in zip(delta,clipped)):return False,False,'collision'
        # Support is authoritative even if a ground-only packet claims air.
        ground=any(-1e-7<=end[1]-box[4]<=1e-5 and
                   end[3]>box[0]+1e-7 and end[0]<box[3]-1e-7 and
                   end[5]>box[2]+1e-7 and end[2]<box[5]-1e-7 for box in boxes)
        return True,ground,None
