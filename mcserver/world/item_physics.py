"""Small swept-AABB item motion; optional, bounded and separate from storage."""
import math
from ..interaction_data import interaction_data


class ItemPhysics:
    __slots__=('data','width','height')
    def __init__(self,width=.25,height=.25):
        self.data=interaction_data();self.width,self.height=width,height

    @staticmethod
    def state(instance,x,y,z,cache):
        if not instance.encoder.min_y<=y<instance.encoder.min_y+instance.encoder.height:return 0
        key=(instance,x,y,z)
        value=cache.get(key)
        if value is None:
            value=instance.get_block(x,y,z)
            if len(cache)<2048:cache[key]=value
        return value

    @staticmethod
    def overlaps(a,b):
        return all(a[i+3]>b[i]+1e-9 and a[i]<b[i+3]-1e-9 for i in range(3))

    @staticmethod
    def moving_boxes(instance, bounds, piston_direction=None):
        redstone = getattr(getattr(instance, 'server', None), '_redstone', None)
        if redstone is not None and redstone.pistons.chunks:
            return redstone.pistons.collision_boxes(instance, bounds, piston_direction)
        return ()

    def clear(self,instance,body,cache):
        bounds = [(math.floor(body[i]) - 1, math.floor(body[i + 3]) + 1) for i in range(3)]
        if any(self.overlaps(body, box) for box in self.moving_boxes(instance, bounds)):
            return False
        for y in range(math.floor(body[1])-1,math.floor(body[4])+2):
            for z in range(math.floor(body[2])-1,math.floor(body[5])+2):
                for x in range(math.floor(body[0])-1,math.floor(body[3])+2):
                    state=self.state(instance,x,y,z,cache)
                    if not state:continue
                    for a,b,c,d,e,f in self.data.boxes(state):
                        if self.overlaps(body,(x+a,y+b,z+c,x+d,y+e,z+f)):return False
        return True

    def move(self,instance,position,velocity,cache):
        x,y,z=position;vx,vy,vz=velocity;r=self.width/2
        state=self.state(instance,math.floor(x),math.floor(y+self.height/2),math.floor(z),cache)
        water=self.data.block(state).name=='water'
        vy=(vy+.0005 if vy<.06 else vy) if water else max(-2.,vy-.04)
        point,clipped,grounded,blocked=self.clip(instance,position,(vx,vy,vz),cache)
        if blocked:return point,(0.,0.,0.),False,False
        vx=0. if abs(clipped[0]-vx)>1e-9 else vx
        vz=0. if abs(clipped[2]-vz)>1e-9 else vz
        if abs(clipped[1]-vy)>1e-9:vy=-vy*.5 if grounded and vy<-.08 else 0.
        drag=.99 if water else (.588 if grounded else .98)
        vx*=drag;vz*=drag;vy*=.98
        resting=grounded and max(abs(vx),abs(vy),abs(vz))<.005
        if resting:vx=vy=vz=0.
        return point,(vx,vy,vz),grounded,resting

    def clip(self,instance,position,delta,cache,*,axis_order=(1,0,2),piston_direction=None):
        """Shared bounded collision only; callers supply forces and response."""
        x,y,z=position;vx,vy,vz=delta;r=self.width/2
        body=[x-r,y,z-r,x+r,y+self.height,z+r]
        bounds=[(math.floor(min(body[i],body[i]+delta[i]))-1,
                 math.floor(max(body[i+3],body[i+3]+delta[i]))+1) for i in range(3)]
        obstacles=[]
        for box in self.moving_boxes(instance, bounds, piston_direction):
            obstacles.append(box)
            if len(obstacles)>512:return position,(0.,0.,0.),False,True
        for by in range(bounds[1][0],bounds[1][1]+1):
            for bz in range(bounds[2][0],bounds[2][1]+1):
                for bx in range(bounds[0][0],bounds[0][1]+1):
                    state=self.state(instance,bx,by,bz,cache)
                    if state==0:continue
                    for a,b,c,d,e,f in self.data.boxes(state):
                        obstacles.append((bx+a,by+b,bz+c,bx+d,by+e,bz+f))
                        if len(obstacles)>512:return position,(0.,0.,0.),False,True
        inside=[box for box in obstacles if self.overlaps(body,box)]
        if inside and piston_direction is not None:
            obstacles = [box for box in obstacles if box not in inside]
        elif inside:
            # Six exits from the union of overlapping boxes, tested against the
            # surrounding real shapes. If enclosed, hold the item until space
            # changes instead of letting it tunnel down through a solid block.
            candidates=[]
            for axis in range(3):
                candidates.append((min(b[axis] for b in inside)-body[axis+3]-1e-6,axis))
                candidates.append((max(b[axis+3] for b in inside)-body[axis]+1e-6,axis))
            for distance,axis in sorted(candidates,key=lambda entry:abs(entry[0])):
                shifted=body.copy();shifted[axis]+=distance;shifted[axis+3]+=distance
                if self.clear(instance,shifted,cache):
                    point=list(position);point[axis]+=distance
                    return tuple(point),(0.,0.,0.),False,True
            return position,(0.,0.,0.),False,True
        # Resolve vertical motion first; a standing item rests on actual slab/
        # stair tops rather than on a full-voxel approximation.
        clipped=list(delta)
        for axis in axis_order:
            other=[i for i in range(3) if i!=axis]
            distance=clipped[axis]
            for box in obstacles:
                if any(body[i+3]<=box[i]+1e-9 or body[i]>=box[i+3]-1e-9 for i in other):continue
                if distance>0 and body[axis+3]<=box[axis]+1e-8:
                    distance=min(distance,max(0.,box[axis]-body[axis+3]))
                elif distance<0 and body[axis]>=box[axis+3]-1e-8:
                    distance=max(distance,min(0.,box[axis+3]-body[axis]))
            clipped[axis]=distance
            body[axis]+=distance;body[axis+3]+=distance
        grounded=vy<0 and clipped[1]>vy+1e-9
        return (x+clipped[0],y+clipped[1],z+clipped[2]),tuple(clipped),grounded,False
