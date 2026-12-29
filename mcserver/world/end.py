"""Fast seeded End islands, stone spires and chorus groves."""
from functools import lru_cache

from ..interaction_data import interaction_data
from .biomes import BiomeSection
from .blocks import ChunkBlocks
from .end_portal import END_LANDING_FLOOR
from .noise import lattice_chunk, lattice_sample


BIOMES = ('the_end','end_highlands','end_midlands','end_barrens','small_end_islands')
_MAIN,_HIGHLANDS,_MIDLANDS,_BARRENS,_SMALL = range(5)
_SPIRES = ((-32,-20),(-29,22),(-8,38),(13,28),(34,6),(24,-31),(-5,-35))
_BELOW = ((0,-1,0),'down')
_NEIGHBORS = (_BELOW,((0,1,0),'up'),((1,0,0),'east'),((-1,0,0),'west'),
              ((0,0,1),'south'),((0,0,-1),'north'))
_BRANCHES = ((1,0),(-1,0),(0,1),(0,-1))


@lru_cache(maxsize=2)
def _material_data(bedrock_caps=False):
    blocks = interaction_data().by_name
    cap = 'bedrock' if bedrock_caps else 'end_rod'
    base = tuple(blocks[name].default for name in ('air','end_stone','obsidian',cap,'chorus_flower'))
    stem = blocks['chorus_plant']
    palette = base+tuple(range(stem.minimum,stem.maximum+1))
    return palette,{state:index for index,state in enumerate(palette)}


@lru_cache(maxsize=16)
def _chorus_states(height,branch):
    dx,dz = _BRANCHES[branch]
    blocks = interaction_data().by_name
    stem,flower = blocks['chorus_plant'],blocks['chorus_flower'].default
    points = {(0,y,0):y==height for y in range(1,height+1)}
    points[dx,height-2,dz] = False
    points[dx,height-1,dz] = True
    return tuple((x,y,z,flower if bloom else stem.state(**{
        direction: (x+offset[0],y+offset[1],z+offset[2]) in points or (direction=='down' and (x,y,z)==(0,1,0))
        for offset,direction in _NEIGHBORS})) for (x,y,z),bloom in points.items())


class EndGenerator:
    """Horizontal profiles, a walkable landing shore and sparse outer islands."""
    is_flat = False
    sea_level = 0
    __slots__ = ('_seed','_gateway_seed','_palette','_codes','_shore_height','_spires','_bedrock_caps')

    def __init__(self,seed=42,*,bedrock_caps=False):
        if type(seed) is not int:
            raise ValueError('seed must be an integer')
        self._seed = seed&0xffffffff
        self._gateway_seed = seed&0xffffffffffff  # Java Random uses 48 bits, terrain uses 32.
        self._bedrock_caps = bool(bedrock_caps)
        self._palette,self._codes = _material_data(self._bedrock_caps)
        self._shore_height = self._column(64,0)[1]
        rows = []
        for x,z in _SPIRES:
            roll = self._hash(x,z,550)
            x,z = x+(roll&7)-3,z+((roll>>3)&7)-3
            ground = self._column(x,z)[1]
            rows.append((x,z,2+((roll>>8)%3),ground+15+((roll>>13)%17)))
        self._spires = tuple(rows)

    @property
    def seed(self):
        return self._seed

    @property
    def bedrock_caps(self):
        return self._bedrock_caps

    @staticmethod
    def _validate(encoder):
        if encoder.dimension!='minecraft:the_end' or encoder.min_y!=0 or encoder.height<128:
            raise ValueError('EndGenerator requires the 26.1 End dimension')

    def _hash(self,x,z,salt):
        value = (x*374761393+z*668265263+self.seed*1274126177+salt*1442695041)&0xffffffff
        value = ((value^(value>>13))*1274126177)&0xffffffff
        return value^(value>>16)

    def island_center(self,gx,gz):
        """Center of the primary island in an outer 96 by 96 cell."""
        roll = self._hash(gx,gz,551)
        return gx*96+40+(roll&15),gz*96+40+((roll>>4)&15)

    def _shape(self,x,z,wide,detail):
        radius_sq = x*x+z*z
        if 65<=x<=102 and abs(z)<=3:
            top = 48+(self._shore_height-48)*max(0,90-x)//25
            return top-9,top,_MAIN
        if radius_sq<122**2:
            radius = 91+(wide-512)//38+(detail-512)//144
            rim = radius*radius-radius_sq
            if rim>=0:
                top = 47+min(rim,5600)//340+(detail-512)//112
                return top-5-min(rim,6800)//275,top,_MAIN
            return -1,-1,_MAIN
        if radius_sq<198**2:
            return -1,-1,_SMALL
        gx,lx = divmod(x,96)
        gz,lz = divmod(z,96)
        roll = self._hash(gx,gz,551)
        dx,dz = lx-(40+(roll&15)),lz-(40+((roll>>4)&15))
        horizontal = 13+((roll>>24)%7)
        slant = ((roll>>27)&7)-4
        distance = (horizontal*dx*dx+(32-horizontal)*dz*dz+slant*dx*dz)//16
        radius = (9+(roll>>12)%6) if roll&3==0 else (21+(roll>>12)%17)
        radius += (detail-512)//128
        rim = radius*radius-distance
        if rim<0:
            if roll&1:
                sx = (15 if roll&64 else 74)+((roll>>8)&7)
                sz = (15 if roll&128 else 74)+((roll>>16)&7)
                edge = (5+(roll>>21)%7)**2-(lx-sx)**2-(lz-sz)**2
                if edge>=0:
                    top = 45+((roll>>25)%17)+(detail-512)//220
                    return top-2-edge//42,top,_SMALL
            return -1,-1,_SMALL
        top = 51+((roll>>18)%18)+min(rim,984)//230+(wide-512)//180
        if roll&3==0:
            return top-3-min(rim,200)//46,top,_SMALL
        kind = _HIGHLANDS if rim>=radius*radius//2 else _MIDLANDS if rim>=radius*radius//5 else _BARRENS
        return top-3-min(rim,1300)//74,top,kind

    def _column(self,x,z):
        return self._shape(x,z,lattice_sample(self._hash,x,z,64,547),lattice_sample(self._hash,x,z,16,548))

    def get_biome(self,x,y,z,encoder):
        self._validate(encoder)
        return encoder.biome_ids['minecraft:'+BIOMES[self._column(x//4*4+2,z//4*4+2)[2]]]

    def _spire(self,x,z):
        if abs(x)>44 or abs(z)>44:
            return -1,False
        for cx,cz,radius,top in self._spires:
            distance = (x-cx)**2+(z-cz)**2
            if distance<=radius*radius:
                return top-int(distance>1),distance==0
        return -1,False

    def _chorus(self,gx,gz):
        roll = self._hash(gx,gz,552)
        if roll&3==0:
            return None
        x,z = gx*6+2+((roll>>9)&1),gz*6+2+((roll>>12)&1)
        _,top,kind = self._column(x,z)
        if kind==_HIGHLANDS:
            return x,top,z,_chorus_states(3+(roll>>16)%4,(roll>>20)&3)
        return None

    @staticmethod
    def _platform(x,z):
        px,_,pz = END_LANDING_FLOOR
        return abs(x-px)<=2 and abs(z-pz)<=2

    def get_block(self,x,y,z,encoder):
        self._validate(encoder)
        if not 0<=y<128:
            return 0
        low,top,kind = self._column(x,z)
        if y==END_LANDING_FLOOR[1] and self._platform(x,z):
            return self._palette[2]
        if low<=y<=top:
            return self._palette[1]
        if kind==_MAIN and top>=0:
            peak,rod = self._spire(x,z)
            if top<y<=peak:
                return self._palette[2]
            if rod and y==peak+1:
                return self._palette[3]
        elif kind!=_MAIN and top>=0 and (tree:=self._chorus(x//6,z//6)) is not None:
            tx,ty,tz,states = tree
            for dx,dy,dz,state in states:
                if (x,y,z)==(tx+dx,ty+dy,tz+dz):
                    return state
        return 0

    def generate(self,cx,cz,encoder):
        self._validate(encoder)
        wide = lattice_chunk(self._hash,cx,cz,64,547)
        detail = lattice_chunk(self._hash,cx,cz,16,548)
        x0,z0 = cx*16,cz*16
        profiles = [self._shape(x0+x,z0+z,wide[z*16+x],detail[z*16+x]) for z in range(16) for x in range(16)]
        chunk = ChunkBlocks(0,encoder.height)
        cells = [encoder.biome_ids['minecraft:'+BIOMES[profiles[z*16+x][2]]] for z in (2,6,10,14) for x in (2,6,10,14)]
        chunk.set_biomes(BiomeSection(cells*4))
        if all(top<0 for _,top,_ in profiles):
            return chunk
        raw = bytearray(32768)
        for index,(low,top,kind) in enumerate(profiles):
            if top<0:
                continue
            x,z = x0+index%16,z0+index//16
            raw[low*256+index:(top+1)*256+index:256] = b'\1'*(top-low+1)
            if self._platform(x,z):
                raw[END_LANDING_FLOOR[1]*256+index] = 2
            if kind==_MAIN:
                peak,rod = self._spire(x,z)
                if peak>top:
                    raw[(top+1)*256+index:(peak+1)*256+index:256] = b'\2'*(peak-top)
                    if rod:
                        raw[(peak+1)*256+index] = 3
        if any(kind!=_MAIN for _,_,kind in profiles):
            for gz in range(z0//6,(z0+15)//6+1):
                for gx in range(x0//6,(x0+15)//6+1):
                    tree = self._chorus(gx,gz)
                    if tree is None:
                        continue
                    tx,ty,tz,states = tree
                    for dx,dy,dz,state in states:
                        x,y,z = tx+dx-x0,ty+dy,tz+dz-z0
                        if 0<=x<16 and 0<=z<16 and profiles[z*16+x][1]>=0:
                            index = (y*16+z)*16+x
                            if not raw[index]:
                                raw[index] = self._codes[state]
        for si in range(8):
            section = raw[si*4096:(si+1)*4096]
            if section.count(0)!=4096:
                chunk.set_section(si,self._palette,section)
        return chunk
