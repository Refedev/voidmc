"""Small swept-AABB item motion; optional, bounded and separate from storage."""
import math
from ..interaction_data import interaction_data
from .physics_blocks import block_friction, bubble_column_info, fluid_flow_vector, is_lava, is_water


# Extrema of the packed 26.1 static collision boxes relative to their owner.
# Moving pistons still use the full neighboring block on each side.
_SHAPE_MIN = (-.25, -.25, -.25)
_SHAPE_MAX = (1.25, 1.5, 1.25)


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
            if len(cache)<8192:cache[key]=value
        return value

    @staticmethod
    def overlaps(a,b):
        return all(a[i+3]>b[i]+1e-9 and a[i]<b[i+3]-1e-9 for i in range(3))

    @staticmethod
    def moving_boxes(instance, bounds, piston_direction=None, *, sweep=None):
        redstone = getattr(getattr(instance, 'server', None), '_redstone', None)
        if redstone is not None and redstone.pistons.chunks:
            if sweep is not None:
                body, delta = sweep
                bounds = [(math.floor(body[i]+min(0., delta[i]))-1,
                           math.floor(body[i+3]+max(0., delta[i]))+1) for i in range(3)]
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
        bx,by,bz=math.floor(x),math.floor(y+self.height/2),math.floor(z)
        state=self.state(instance,bx,by,bz,cache) if abs(bx)<30000000 and abs(bz)<30000000 else 0
        water=is_water(self.data,state)
        lava=not water and is_lava(self.data,state)
        if water:
            fx,fy,fz=fluid_flow_vector(instance,bx,by,bz,'water',self.data,self.state,cache)
            vx+=fx*.014;vy+=fy*.014;vz+=fz*.014
            bubble=bubble_column_info(instance,bx,by,bz,self.data,self.state,cache)
            if bubble is not None:
                drag_down,at_surface=bubble
                vy=max(-.9 if at_surface else -.3,vy-.03) if drag_down else min(1.8 if at_surface else .7,vy+(.1 if at_surface else .06))
            elif vy<.06:
                vy=min(.06,vy+.0005)
        elif lava:
            fx,fy,fz=fluid_flow_vector(instance,bx,by,bz,'lava',self.data,self.state,cache)
            vx+=fx*.0023333333333333335;vy+=fy*.0023333333333333335;vz+=fz*.0023333333333333335
            if vy<.06:vy=min(.06,vy+.0005)
        else:
            vy=max(-2.,vy-.04)
        point,clipped,grounded,blocked=self.clip(instance,position,(vx,vy,vz),cache)
        if blocked:return point,(0.,0.,0.),False,False
        vx=0. if abs(clipped[0]-vx)>1e-9 else vx
        vz=0. if abs(clipped[2]-vz)>1e-9 else vz
        if abs(clipped[1]-vy)>1e-9:vy=-vy*.5 if grounded and vy<-.08 else 0.
        if water:
            drag=.99
        elif lava:
            drag=.95
        elif grounded:
            gx,gy,gz=math.floor(point[0]),math.floor(point[1]-.2),math.floor(point[2])
            below=self.state(instance,gx,gy,gz,cache) if abs(gx)<30000000 and abs(gz)<30000000 else 0
            drag=block_friction(self.data,below,.6)*.98
        else:
            drag=.98
        vx*=drag;vz*=drag;vy*=.98
        resting=grounded and not water and not lava and max(abs(vx),abs(vy),abs(vz))<.005
        if resting:vx=vy=vz=0.
        return point,(vx,vy,vz),grounded,resting

    def clip(self,instance,position,delta,cache,*,axis_order=(1,0,2),piston_direction=None):
        """Shared bounded collision only; callers supply forces and response."""
        x,y,z=position;vx,vy,vz=delta;r=self.width/2
        body=[x-r,y,z-r,x+r,y+self.height,z+r]
        bounds=[(math.floor(body[i]+min(0.,delta[i])-(_SHAPE_MAX[i]-1.)),
                 math.floor(body[i+3]+max(0.,delta[i])-_SHAPE_MIN[i])) for i in range(3)]
        obstacles=[]
        for box in self.moving_boxes(instance, bounds, piston_direction, sweep=(body, delta)):
            obstacles.append(box)
            if len(obstacles)>512:return position,(0.,0.,0.),False,True
        low, high = y+min(0.,vy), y+self.height+max(0.,vy)
        for by in range(bounds[1][0],bounds[1][1]+1):
            fringe = by+1 <= low or by >= high
            for bz in range(bounds[2][0],bounds[2][1]+1):
                for bx in range(bounds[0][0],bounds[0][1]+1):
                    state=self.state(instance,bx,by,bz,cache)
                    if not state or (fringe and self.data.full_cube(state)):continue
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
