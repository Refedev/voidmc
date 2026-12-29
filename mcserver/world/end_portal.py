"""Geometry for Java 26.1 End frames, portal surfaces and the landing platform."""
from dataclasses import dataclass
from math import floor

from ..interaction_data import interaction_data


END_ARRIVAL = (100.5, 49., .5)
END_LANDING_FLOOR = (100, 48, 0)
END_PORTAL_LOW = 6/16
END_PORTAL_HIGH = 12/16
_DIRECTIONS = {'north':(0,-1), 'south':(0,1), 'west':(-1,0), 'east':(1,0)}


@dataclass(frozen=True,slots=True)
class EndPortalSquare:
    center: tuple[int,int,int]

    def interior(self):
        x,y,z = self.center
        for dx in (-1,0,1):
            for dz in (-1,0,1):
                yield x+dx,y,z+dz

    def frame(self):
        x,y,z = self.center
        for step in (-1,0,1):
            yield (x+step,y,z-2),'south'
            yield (x+step,y,z+2),'north'
            yield (x-2,y,z+step),'east'
            yield (x+2,y,z+step),'west'

    def chunks(self):
        x,_,z = self.center
        return tuple((cx,cz) for cx in range((x-1)//16,(x+1)//16+1)
                     for cz in range((z-1)//16,(z+1)//16+1))

    def contacts(self,position,width=.6,height=1.8):
        """Yield portal cells intersecting the body, defaulting to a standing player."""
        x,y,z = self.center
        px,py,pz = position
        radius = width/2
        if py>=y+END_PORTAL_HIGH or py+height<=y+END_PORTAL_LOW:
            return
        for bx in range(max(x-1,floor(px-radius+1e-7)),min(x+1,floor(px+radius-1e-7))+1):
            for bz in range(max(z-1,floor(pz-radius+1e-7)),min(z+1,floor(pz+radius-1e-7))+1):
                yield bx,y,bz


class EndPortalGeometry:
    __slots__ = ('portal','obsidian','frames','empty')

    def __init__(self):
        blocks = interaction_data().by_name
        frame = blocks['end_portal_frame']
        self.frames = {facing:(frame.state(facing=facing,eye=False),frame.state(facing=facing,eye=True))
                       for facing in _DIRECTIONS}
        self.empty = {states[0]:facing for facing,states in self.frames.items()}
        self.obsidian = blocks['obsidian'].default
        self.portal = blocks['end_portal'].default

    def completed(self,read,position,facing):
        """Test the three squares adjacent to an inward-facing frame."""
        x,y,z = position
        dx,dz = _DIRECTIONS[facing]
        for offset in (0,-1,1):
            square = EndPortalSquare((x+2*dx+offset*dz,y,z+2*dz+offset*dx))
            if all(read(cell)==self.frames[direction][1] for cell,direction in square.frame()):
                return square
        return None


def landing_cells(center=END_LANDING_FLOOR):
    x,y,z = center
    return ((x+dx,y+dy,z+dz,dy==0) for dx in range(-2,3) for dz in range(-2,3) for dy in range(4))
