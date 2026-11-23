"""Bounded terrestrial motion over the shared native block collision shapes.

Air/knockback order follows inspected 26.1 LivingEntity/Direction bytecode.
Surface friction is application policy; fluids, stepping, entities and effects
need additional policies. This does not emulate every living entity's travel.
"""
import math
import struct
from .item_physics import ItemPhysics


class LivingPhysics(ItemPhysics):
    __slots__=('gravity','friction','max_cells')

    def __init__(self,width,height,*,gravity=.08,friction=.6,max_cells=4096):
        if not all(math.isfinite(v) for v in (width,height,gravity,friction)):
            raise ValueError('finite physics parameters required')
        if not 0<width<=4 or not 0<height<=8 or not 0<gravity<=1 or not 0<=friction<=1:
            raise ValueError('terrestrial physics dimensions/forces outside limits')
        if type(max_cells) is not int or not 1<=max_cells<=4096:raise ValueError('max_cells must be 1..4096')
        super().__init__(width,height)
        self.gravity,self.friction,self.max_cells=gravity,struct.unpack('>f',struct.pack('>f',friction))[0],max_cells

    def move(self,instance,position,velocity,cache,*,on_ground=False):
        # Forces follow movement, so a new zero-velocity falling body first
        # acquires gravity, then moves on the next simulation step.
        velocity=tuple(0. if abs(v)<.003 else v for v in velocity)
        r=self.width/2
        body=(position[0]-r,position[1],position[2]-r,
              position[0]+r,position[1]+self.height,position[2]+r)
        cells=math.prod(math.floor(max(body[i+3],body[i+3]+velocity[i]))-
                        math.floor(min(body[i],body[i]+velocity[i]))+3 for i in range(3))
        if cells>self.max_cells:return position,(0.,0.,0.),False,True
        order=(1,2,0) if abs(velocity[0])<abs(velocity[2]) else (1,0,2)
        point,clipped,grounded,blocked=self.clip(instance,position,velocity,cache,axis_order=order)
        if blocked:return point,(0.,0.,0.),False,True
        # A zero vertical delta does not probe support; keep the previous
        # ground state until the gravity step actually probes downwards.
        grounded=grounded or (on_ground and velocity[1]==0)
        drag=struct.unpack('>f',struct.pack('>f',(self.friction if on_ground else 1.)*.9100000262260437))[0]
        vx=0. if abs(clipped[0]-velocity[0])>1e-9 else velocity[0]*drag
        vz=0. if abs(clipped[2]-velocity[2])>1e-9 else velocity[2]*drag
        vy=0. if abs(clipped[1]-velocity[1])>1e-9 else velocity[1]
        vy=max(-4.,(vy-self.gravity)*.9800000190734863)
        resting=grounded and max(abs(vx),abs(vz))<.003
        return point,(0.,0.,0.) if resting else (vx,vy,vz),grounded,resting

    @staticmethod
    def knockback(velocity,direction,strength,on_ground,resistance=0.):
        strength*=1-resistance
        if strength<=0:return velocity
        dx,dz=direction;length=math.hypot(dx,dz)
        if length<1e-8:dx,dz,length=1.,0.,1.
        vx,vy,vz=velocity
        return (vx/2+dx/length*strength,
                min(.4,vy/2+strength) if on_ground else vy,
                vz/2+dz/length*strength)
