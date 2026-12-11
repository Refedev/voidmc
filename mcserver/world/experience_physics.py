"""XP-specific forces and collision response over the shared shape solver."""
import math
from .item_physics import ItemPhysics
from .experience import f32
from .physics_blocks import block_friction, fluid_flow_vector, is_water


class ExperiencePhysics(ItemPhysics):
    def __init__(self):super().__init__(.5,.5)

    def move(self,instance,position,velocity,cache,target=None):
        x,y,z=position;vx,vy,vz=velocity
        bx,by,bz=math.floor(x),math.floor(y+f32(f32(.5)*f32(.85))),math.floor(z)
        state=self.state(instance,bx,by,bz,cache) if abs(bx)<30000000 and abs(bz)<30000000 else 0
        water=is_water(self.data,state)
        if water:
            vx*=f32(.99);vz*=f32(.99);vy=min(vy+float(f32(.0005)),float(f32(.06)))
            fx,fy,fz=fluid_flow_vector(instance,bx,by,bz,'water',self.data,self.state,cache)
            vx+=fx*.014;vy+=fy*.014;vz+=fz*.014
        else:vy-=.03
        if target is not None:
            dx,dy,dz=(target[i]-position[i] for i in range(3));distance=math.sqrt(dx*dx+dy*dy+dz*dz)
            if distance>1e-12:
                force=(1-distance/8)**2*.1/distance;vx+=dx*force;vy+=dy*force;vz+=dz*force
        point,clipped,grounded,blocked=self.clip(instance,position,(vx,vy,vz),cache)
        if blocked:return point,(0.,0.,0.),False,True
        if grounded:
            gx,gy,gz=math.floor(point[0]),math.floor(point[1]-.2),math.floor(point[2])
            below=self.state(instance,gx,gy,gz,cache) if abs(gx)<30000000 and abs(gz)<30000000 else 0
            slip=block_friction(self.data,below,.6)
            horizontal=f32(f32(slip)*f32(.98))
        else:
            horizontal=f32(.98)
        ox,oy,oz=vx,vy,vz
        vx=0. if abs(clipped[0]-ox)>1e-9 else ox*horizontal
        vz=0. if abs(clipped[2]-oz)>1e-9 else oz*horizontal
        vy=0. if abs(clipped[1]-oy)>1e-9 else oy*horizontal
        if grounded and oy<-.03:vy=-oy*.4
        resting=grounded and not water and target is None and max(abs(vx),abs(vy),abs(vz))<.005
        if resting:vx=vy=vz=0.
        return point,(vx,vy,vz),grounded,resting
