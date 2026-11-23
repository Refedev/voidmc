"""Small cooperative ground path search; a bounded application navigation policy."""
import heapq
import math
from .item_physics import ItemPhysics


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
