"""Bounded ground path searches and short obstacle detours for flying entities."""
import heapq
import math
from .block_ray import BlockRay
from .item_physics import ItemPhysics, _SHAPE_MAX, _SHAPE_MIN
from ..interaction_data import interaction_data


def _intersects_flight(start, delta, origin, box, r, height):
    # Expand each obstacle by the body relative to its feet. A tangent is safe.
    a,b,c,d,e,f=box
    expanded=(a-r,b-height,c-r,d+r,e-1e-8,f+r)
    return BlockRay._ray_box(start,delta,origin,expanded,1.) is not None


def flight_clear(entity, end, *, start=None, cache=None):
    """Sweep the flying body over a short segment, including moving piston heads."""
    world=entity.instance
    if start is None:start=entity.position
    if math.dist(start,end)>3.000001:return False
    r=entity.width*.5-1e-8
    height=entity.height-1e-8
    if (not world.encoder.min_y<=end[1]<=world.encoder.min_y+world.encoder.height-height
            or abs(end[0])+r>=29999999 or abs(end[2])+r>=29999999):
        return False
    delta=tuple(b-a for a,b in zip(start,end))
    x,y,z=start
    body=(x-r,y,z-r,x+r,y+height,z+r)
    bounds=[(math.floor(body[i]+min(0.,delta[i])-(_SHAPE_MAX[i]-1.)),
             math.floor(body[i+3]+max(0.,delta[i])-_SHAPE_MIN[i])) for i in range(3)]
    for box in ItemPhysics.moving_boxes(world,bounds,sweep=(body,delta)):
        if _intersects_flight(start,delta,(0.,0.,0.),box,r,height):return False
    data=interaction_data()
    low,high=min(y,end[1]),max(y,end[1])+height
    for by in range(max(bounds[1][0],world.encoder.min_y),min(bounds[1][1]+1,world.encoder.min_y+world.encoder.height)):
        fringe=by+1<=low or by>=high
        for bz in range(bounds[2][0],bounds[2][1]+1):
            for bx in range(bounds[0][0],bounds[0][1]+1):
                if abs(bx)>=30000000 or abs(bz)>=30000000:return False
                state=(world.get_block(bx,by,bz) if cache is None else ItemPhysics.state(world,bx,by,bz,cache))
                if not state or (fringe and data.full_cube(state)):continue
                for box in data.boxes(state):
                    if _intersects_flight(start,delta,(bx,by,bz),box,r,height):return False
    return True


def flight_detour(entity, goal):
    """Try up to eight short detours. Never retain sampled blocks between ticks."""
    start=entity.position
    distance=math.dist(start,goal)
    if distance<1e-8:return ()
    direction=tuple((b-a)/distance for a,b in zip(start,goal))
    dx,dy,dz=direction
    if abs(dy)>.8:
        sides=((1,0,0),(-1,0,0),(0,0,1),(0,0,-1))
    else:
        horizontal=math.hypot(dx,dz)
        sides=((0,1,0),(-dz/horizontal,0,dx/horizontal),(dz/horizontal,0,-dx/horizontal),(0,-1,0))
    ahead=tuple(a+v*min(distance,2.25) for a,v in zip(start,direction))
    cache=_ReadCache()
    for offset in (1.,2.):
        for side in sides:
            first=tuple(a+v*offset for a,v in zip(start,side))
            second=tuple(a+v*offset for a,v in zip(ahead,side))
            if (flight_clear(entity,first,cache=cache)
                    and flight_clear(entity,second,start=first,cache=cache)
                    and flight_clear(entity,ahead,start=second,cache=cache)):
                return (first,second)
    return ()


class _ReadCache(dict):
    __slots__=()
    def __setitem__(self,key,value):
        if len(self)<256:super().__setitem__(key,value)


class GroundSearch:
    __slots__=('instance','solver','goal','limit','heap','cost','parent','cache','path','done','serial','best','closed')
    def __init__(self,instance,start,goal,width,height,*,limit=128):
        if type(limit) is not int or not 8<=limit<=512:raise ValueError('navigation limit must be 8..512')
        self.instance=instance;self.solver=ItemPhysics(width,height);self.limit=limit
        self.goal=(math.floor(goal[0]),round(goal[1]*2)/2,math.floor(goal[2]))
        start=(math.floor(start[0]),round(start[1]*2)/2,math.floor(start[2]))
        self.heap=[(self.heuristic(start),0,start)];self.cost={start:0.};self.parent={}
        self.cache=_ReadCache();self.path=();self.done=False;self.serial=0;self.best=start
        self.closed=set()

    def heuristic(self,node):
        return abs(node[0]-self.goal[0])+abs(node[2]-self.goal[2])+abs(node[1]-self.goal[1])

    def standing(self,x,y,z):
        data=self.solver.data;tops=[]
        for by in range(math.floor(y)-2,math.floor(y)+2):
            state=self.solver.state(self.instance,x,by,z,self.cache)
            if data.block(state).name in ('water','lava','cactus','magma_block','fire','soul_fire','powder_snow'):continue
            for a,b,c,d,e,f in data.boxes(state):
                top=by+e
                if a<=.5<=d and c<=.5<=f and y-1<=top<=y+1:tops.append(top)
        r=self.solver.width/2
        for top in sorted(set(tops),reverse=True):
            body=(x+.5-r,top,z+.5-r,x+.5+r,top+self.solver.height,z+.5+r)
            if self.solver.clear(self.instance,body,self.cache):return (x,top,z)
        return None

    def finish(self,node):
        path=[]
        while node in self.parent:
            path.append((node[0]+.5,node[1],node[2]+.5));node=self.parent[node]
        self.path=tuple(reversed(path));self.done=True
        self.heap.clear();self.cost.clear();self.parent.clear();self.cache.clear();self.closed.clear()

    def advance(self):
        """One node expansion; caller owns round-robin/time scheduling."""
        if self.done:return
        if not self.heap:self.finish(self.best);return
        _,_,node=heapq.heappop(self.heap)
        if node in self.closed:return
        self.closed.add(node)
        if self.heuristic(node)<self.heuristic(self.best):self.best=node
        if self.heuristic(node)<=1 or len(self.cost)>=self.limit:self.finish(self.best);return
        for dx,dz in ((1,0),(0,1),(-1,0),(0,-1)):
            candidate=self.standing(node[0]+dx,node[1],node[2]+dz)
            if candidate is None:continue
            if candidate in self.closed:continue
            cost=self.cost[node]+1+abs(candidate[1]-node[1])
            if cost>=self.cost.get(candidate,math.inf):continue
            if candidate not in self.cost and len(self.cost)>=self.limit:break
            self.cost[candidate]=cost;self.parent[candidate]=node;self.serial+=1
            heapq.heappush(self.heap,(cost+self.heuristic(candidate),self.serial,candidate))
            if len(self.heap)>=self.limit*4:self.finish(self.best);return
        # Each retained search has at most256 block read entries.
