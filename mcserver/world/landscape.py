"""Fast decorated terrain: shared2D lattice samples, bulk columns, no3D noise."""
from functools import lru_cache
import json
from pathlib import Path
import sys
from types import MappingProxyType
from ..cache import ByteCache
from .blocks import ChunkBlocks
from .biomes import BiomeSection
from . import caves as cave_shapes, geology, surface_details

_BIOMES=('plains','forest','desert','taiga','snowy_plains','beach','ocean','river','stony_peaks','birch_forest','savanna','swamp')
PLAIN,FOREST,DESERT,TAIGA,SNOW,BEACH,OCEAN,RIVER,ROCK,BIRCH,SAVANNA,SWAMP=range(12)
_PLANTS = ('air','short_grass','poppy','dandelion','fern','dead_bush','snow','short_dry_grass','tall_dry_grass')
_CANE_SOILS = frozenset(('sand','grass_block','mud'))
_CARDINAL = ((1, 0), (0, 1), (-1, 0), (0, -1))
_TREE_REACH = 4
_DETAIL_HEIGHT = 4  # Three rock layers and one optional cover.


def _inside_crown(x, z, radius):
    x, z = abs(x), abs(z)
    return x <= radius and z <= radius and not (radius and x == z == radius)


@lru_cache(maxsize=4)
def _crown_offsets(radius):
    return tuple((x,z) for z in range(-radius,radius+1) for x in range(-radius,radius+1)
                 if _inside_crown(x,z,radius))


@lru_cache(maxsize=24)
def _tree_layout(tree, height, direction):
    if tree == 'acacia':
        dx, dz = _CARDINAL[direction]
        trunk = ((0, 0),) * (height-2) + ((dx, dz), (2*dx, 2*dz))
        crown = ((height-1, dx, dz, 1), (height, 2*dx, 2*dz, 2), (height+1, 2*dx, 2*dz, 1))
    elif tree == 'spruce':
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((2, 1, 2, 1, 1, 0), height-4))
    elif tree == 'swamp_oak':
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((3, 3, 2, 1), height-2))
    else:
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((2, 2, 1, 1), height-2))
    return trunk, crown

@lru_cache(maxsize=8)
def _curve(scale):return tuple(t*t*(3*scale-2*t) for t in range(scale))

@lru_cache(maxsize=1)
def _terrain_tables():
    raw=json.loads((Path(__file__).parents[1]/'data/worldgen.json').read_text(encoding='utf-8'))
    materials=raw['materials']
    codes={name:index for index,name in enumerate(materials)}
    palette=tuple(materials.values())
    runs=tuple(bytes((index,))*16 for index in range(len(palette)))
    plant_codes=frozenset(codes[name] for name in _PLANTS)
    plant_states=frozenset(materials[name] for name in _PLANTS)
    return (MappingProxyType(materials),MappingProxyType(raw['geology']),palette,MappingProxyType(codes),
            runs,plant_codes,plant_states)


class LandscapeGenerator:
    is_flat=False
    __slots__=('_seed','_sea_level','materials','geology','rock_boundary','_palette','_codes','_runs','_plant_codes','_plant_states','_samples','sample_cache_bytes','sample_cache_entries','caves','_cave_key','_passages','_deposits','surface_details','_detail_cell','_detail')
    def __init__(self,seed=42,sea_level=62,*,caves=True,surface_details=True,sample_cache_bytes=16*1024,sample_cache_entries=128):
        if type(seed) is not int or type(sea_level) is not int:raise ValueError('integer seed and sea level required')
        if any(type(v) is not int or v<0 for v in (sample_cache_bytes,sample_cache_entries)):raise ValueError('nonnegative sample cache bounds required')
        self.caves = caves
        self.surface_details = surface_details
        self._samples=None;self.seed=seed;self.sea_level=sea_level
        (self.materials,self.geology,self._palette,self._codes,self._runs,self._plant_codes,self._plant_states)=_terrain_tables()
        self.sample_cache_bytes,self.sample_cache_entries=sample_cache_bytes,sample_cache_entries

    @property
    def seed(self):
        return self._seed

    @seed.setter
    def seed(self,value):
        if type(value) is not int:
            raise ValueError('integer seed required')
        self._seed=value&0xffffffff
        self._cave_key, self._passages, self._deposits = None, (), ()
        self._detail_cell = self._detail = None
        self._samples=None

    @property
    def sea_level(self):
        return self._sea_level

    @sea_level.setter
    def sea_level(self,value):
        if type(value) is not int:
            raise ValueError('integer sea level required')
        self._sea_level=value
        self._cave_key, self._passages, self._deposits = None, (), ()
        self._detail_cell = self._detail = None
        self.rock_boundary = ((value - 62) // 16) * 16
        self._samples=None

    def _hash(self,x,z,salt=0):
        n=(x*374761393+z*668265263+self.seed*1274126177+salt*1442695041)&0xffffffff
        n=((n^(n>>13))*1274126177)&0xffffffff;return n^(n>>16)

    def _noise(self,x,z,scale,salt):
        gx,tx=divmod(x,scale);gz,tz=divmod(z,scale);curve=_curve(scale);tx,tz=curve[tx],curve[tz];u=scale**3
        a=self._hash(gx,gz,salt)&1023;b=self._hash(gx+1,gz,salt)&1023
        c=self._hash(gx,gz+1,salt)&1023;d=self._hash(gx+1,gz+1,salt)&1023
        return ((a*(u-tx)+b*tx)*(u-tz)+(c*(u-tx)+d*tx)*tz)//(u*u)

    def _grid(self,cx,cz,scale,salt):
        # Chunk boundaries align to every selected lattice scale. Only four
        # hashes per layer are needed for all256 columns in this chunk.
        gx,ox=divmod(cx*16,scale);gz,oz=divmod(cz*16,scale);curve=_curve(scale);u=scale**3
        a=self._hash(gx,gz,salt)&1023;b=self._hash(gx+1,gz,salt)&1023
        c=self._hash(gx,gz+1,salt)&1023;d=self._hash(gx+1,gz+1,salt)&1023
        values=[];denom=u*u
        weights = curve[ox:ox + 16]
        for z in range(16):
            tz=curve[oz+z];left=a*(u-tz)+c*tz;right=b*(u-tz)+d*tz
            base, delta = left * u, right - left
            values.extend((base + delta * weight) // denom for weight in weights)
        return values

    def _height(self,continental,coarse,detail,river):
        h=self.sea_level-10+continental*12//1024+coarse*25//1024+detail*4//1024;distance=abs(river-512)
        if distance<24:h=min(h,self.sea_level-3+distance*distance//128)
        elif distance<48 and h>self.sea_level+1:h=self.sea_level+1+(distance-24)*(h-self.sea_level-1)//24
        return h
    def height_at(self,x,z):
        return self._height(self._noise(x,z,512,101),self._noise(x,z,64,1),self._noise(x,z,16,2),self._noise(x,z,128,104))
    def _kind(self,h,heat,moisture,river,continental):
        sea=self.sea_level
        if (sea-3<=h<=sea+2 and moisture>=620
                and 380<=heat<=790 and continental>=310):return SWAMP
        if h<sea-1:return RIVER if abs(river-512)<24 and continental>384 else OCEAN
        if h<=sea+1:return BEACH
        if h>sea+22:return ROCK
        if heat<330:return SNOW
        if heat>675:
            if moisture<500:return DESERT
            if moisture<640:return SAVANNA
        if heat<480 and moisture>580:return TAIGA
        if moisture>640:return FOREST
        if moisture>530:return BIRCH
        return PLAIN
    def _column(self,x,z):
        cache=self._samples
        if cache is None and self.sample_cache_bytes and self.sample_cache_entries:
            cache=self._samples=ByteCache(self.sample_cache_bytes,self.sample_cache_entries)
        key=(x,z)
        if cache is not None:
            value=cache.get(key)
            if value is not None:return value
        continental=self._noise(x,z,512,101);river=self._noise(x,z,128,104)
        h=self._height(continental,self._noise(x,z,64,1),self._noise(x,z,16,2),river)
        value=(h,self._kind(h,self._noise(x,z,256,105),self._noise(x,z,256,106),river,continental))
        if cache is not None:cache.put(key,value,sys.getsizeof(key)+sys.getsizeof(value)+4*sys.getsizeof(0))
        return value
    def biome_at(self,x,z):return _BIOMES[self._column(x,z)[1]]
    def get_biome(self,x,y,z,encoder):
        # Quart centers are stable across chunk edges and match the64-cell
        # section payload, including the native4x4 block resolution.
        name=self.biome_at((x//4)*4+2,(z//4)*4+2)
        return encoder.biome_ids['minecraft:'+name]
    def _region(self, x, z):
        key = (x//64, z//64)
        if self._cave_key != key:
            self._passages, self._deposits = cave_shapes.region(self, *key)
            self._cave_key = key
        return self._passages

    def _carved(self, x, y, z, ground=None):
        if not self.caves or not self.sea_level-70 <= y <= self.sea_level+32:
            return False
        if ground is not None and ground <= self.sea_level+2 and y > ground-4:
            return False
        lx, lz = x%64, z%64
        for passage in self._region(x,z):
            if passage.contains(lx,y,lz):
                return True
        return False

    def spawn(self,x=0,z=0):
        # An entrance may remove the nominal surface. Its floor is still a
        # valid spawn support and lies only a few blocks below the opening.
        ground = y = self.height_at(x,z)
        while self._carved(x,y,z,ground):
            y -= 1
        if self.surface_details and y == ground and ground > self.sea_level:
            stack = self._detail_stack(x, z, ground)
            if stack is not None:
                y += len(stack)
        return x+.5, (max(self.sea_level,y) if ground<=self.sea_level else y)+2., z+.5

    def find_dry_spawn(self, encoder, x=0, z=0, *, radius=64):
        """Find a supported dry position near a column, or return None.

        Sample small rings exactly and larger rings every four blocks. This
        startup search uses the scalar sampler without generating a chunk.
        """
        if type(x) is not int or type(z) is not int:
            raise ValueError('spawn column coordinates must be integers')
        if type(radius) is not int or not 0 <= radius <= 128:
            raise ValueError('spawn search radius must be 0..128')
        self._validate(encoder)

        def candidate(bx, bz):
            ground = self.height_at(bx, bz)
            if ground <= self.sea_level or ground + 2 >= encoder.min_y + encoder.height:
                return None
            if self._carved(bx, ground, bz, ground):
                return None
            if all(self.get_block(bx, y, bz, encoder) in self._plant_states
                   for y in (ground + 1, ground + 2)):
                return bx + .5, float(ground + 1), bz + .5
            return None

        point = candidate(x, z)
        if point is not None:
            return point
        for distance in range(1, radius + 1):
            if distance > 4 and distance % 4 and distance != radius:
                continue
            step = 1 if distance <= 4 else 4
            for offset in range(-distance, distance, step):
                for dx, dz in ((offset, distance), (distance, -offset),
                               (-offset, -distance), (-distance, offset)):
                    point = candidate(x + dx, z + dz)
                    if point is not None:
                        return point
        return None

    def _validate(self,encoder):
        if not encoder.min_y+16<=self.sea_level<=encoder.min_y+encoder.height-33:raise ValueError('landscape requires16 blocks below and32 above sea level')

    def _surface(self,x,z,h,kind):
        if kind==SWAMP:
            patch=self._hash(x//4,z//4,12)
            if h<self.sea_level:return 'clay' if patch%7==0 else 'mud'
            return 'mud' if patch&3==0 else 'grass_block'
        if h<=self.sea_level+1:return 'gravel' if self._hash(x//3,z//3,12)%5==0 else 'sand'
        if kind==DESERT:return 'sand'
        if kind==ROCK:
            if h>=self.sea_level+27:return 'snow_block'
            ore=self._hash(x//2,z//2,37)
            return ('coal_ore' if ore&1 else 'iron_ore') if ore%17==0 else 'stone'
        if kind==SNOW:return 'snowy_grass_block'
        if kind==TAIGA and self._hash(x//4,z//4,13)%4==0:return 'podzol'
        return 'grass_block'

    def _soil(self,h,kind):
        if kind==ROCK:return 'stone'
        if kind!=SWAMP and (kind==DESERT or h<=self.sea_level+1):return 'sand'
        return 'dirt'

    def _shore_plant(self,x,z,h,kind,surface,nearby_height):
        sea=self.sea_level
        roll=self._hash(x,z,14)
        if h<sea:
            if kind==SWAMP and roll%6==0 and self._hash(x//5,z//5,15)&3:
                return 'lily_pad',sea+1,1
            return None
        if h==sea and surface in _CANE_SOILS and roll%5<2 and self._hash(x//5,z//5,15)&3:
            if any(nearby_height(x+dx,z+dz)<sea for dx,dz in _CARDINAL):
                return 'sugar_cane',h+1,1+(roll>>10)%3
        if kind==SWAMP:
            if roll%13==0:return 'firefly_bush',h+1,1
            if roll%7==0:return 'blue_orchid',h+1,1
            if roll%5==0:return 'short_grass',h+1,1
        return None

    def _decor(self,x,z,h,kind):
        if h<=self.sea_level+1 or kind==ROCK:return None,0
        roll=self._hash(x,z,6)
        if kind==SNOW:return 'snow',1
        if kind==DESERT:
            if roll%113==0 and all(self.height_at(x+dx,z+dz)<=h for dx,dz in ((1,0),(-1,0),(0,1),(0,-1))):return 'cactus',1+(roll>>16)%3
            return ('dead_bush',1) if roll%29==0 else (None,0)
        patch=self._hash(x//7,z//7,23)
        if kind==SAVANNA and (patch & 3) != 0 and roll%5 == 0:
            return ('tall_dry_grass' if (roll >> 8) % 3 == 0 else 'short_dry_grass'), 1
        if roll%17==0 and patch%5==0:return ('poppy' if patch&1 else 'dandelion'),1
        if roll%5==0:return ('fern' if kind==TAIGA else 'short_grass'),1
        return None,0
    def _trees(self,x0,x1,z0,z1):
        for gz in range((z0-_TREE_REACH)//8,(z1+_TREE_REACH)//8+1):
            for gx in range((x0-_TREE_REACH)//8,(x1+_TREE_REACH)//8+1):
                noise=self._hash(gx,gz,11);x,z=gx*8+1+(noise>>8)%6,gz*8+1+(noise>>12)%6
                if not x0-_TREE_REACH<=x<=x1+_TREE_REACH or not z0-_TREE_REACH<=z<=z1+_TREE_REACH:continue
                h,kind=self._column(x,z)
                if kind==SWAMP:
                    if (h>=self.sea_level and noise%4==0 and x0-3<=x<=x1+3 and z0-3<=z<=z1+3
                            and self._surface(x,z,h,kind)=='grass_block'):
                        height=5+(noise>>16)%3
                        yield x,z,h,'oak',_tree_layout('swamp_oak',height,0)
                    continue
                if h<=self.sea_level+2 or h>self.sea_level+20:continue
                if kind!=SAVANNA and (not x0-2<=x<=x1+2 or not z0-2<=z<=z1+2):continue
                if kind==PLAIN and noise%4==0:tree='oak'
                elif kind==FOREST and noise%3:tree='birch' if (noise>>5)%7==0 else 'oak'
                elif kind==BIRCH and noise%3:tree='birch'
                elif kind==TAIGA and noise%3:tree='spruce'
                elif kind==SNOW and noise%6==0:tree='spruce'
                elif kind==SAVANNA and noise%5==0:tree='acacia'
                else:continue
                if self._carved(x,h,z,h):continue
                direction = (noise >> 20) & 3 if tree == 'acacia' else 0
                trunk=(6+(noise>>16)%3) if tree=='spruce' else ((5 if tree in ('birch','acacia') else 4)+(noise>>16)%2)
                yield x,z,h,tree,_tree_layout(tree,trunk,direction)

    def _surface_detail(self, cell_x, cell_z):
        key = cell_x, cell_z, bool(self.caves)
        if self._detail_cell != key:
            self._detail = surface_details.plan(self, cell_x, cell_z, _BIOMES)
            self._detail_cell = key
        return self._detail

    def _detail_stack(self, x, z, ground):
        detail = self._surface_detail(x >> 5, z >> 5)
        return detail.stack(self, x, z, ground) if detail is not None else None

    def get_block(self,x,y,z,encoder):
        self._validate(encoder);m=self.materials
        if y==encoder.min_y:return m['bedrock']
        if y<self.sea_level-14:
            if self._carved(x,y,z):return 0
            state = geology.state_at(self,x,y,z)
            if self.caves and self.sea_level-70 <= y <= self.sea_level-18 and state in (m['stone'],self.geology['deepslate']):
                # _carved has selected this region even if the point is solid.
                for px,py,pz,rock in self._deposits:
                    if abs(y-py)<=1 and abs(y-py)<=cave_shapes.seam_half_height(x%64-px,z%64-pz):
                        return rock
            return state
        h,kind=self._column(x,z)
        if y<=h:
            if self._carved(x,y,z,h):return 0
            if y == h:
                return m[self._surface(x, z, h, kind)]
            if y >= h - 3:
                return m[self._soil(h, kind)]
            return m['sandstone' if kind == DESERT and y == h - 4 else 'stone']
        if y<=self.sea_level:return m['water']
        result=0
        above = y - h - 1
        if self.surface_details and above < _DETAIL_HEIGHT and h > self.sea_level:
            stack = self._detail_stack(x, z, h)
            if stack is not None and above < len(stack):
                result = self._palette[stack[above]]
        if not result and (h==self.sea_level or kind==SWAMP):
            surface=self._surface(x,z,h,kind)
            plant=self._shore_plant(x,z,h,kind,surface,self.height_at)
            if plant is not None:
                name,start,count=plant
                if start<=y<start+count:result=m[name]
        elif not result:
            decor,height=self._decor(x,z,h,kind)
            if decor and y<=h+height and not self._carved(x,h,z,h):result=m[decor]
        for tx,tz,base,tree,(trunk,crown) in self._trees(x,x,z,z):
            dx,dz=x-tx,z-tz;dy=y-base
            if 1<=dy<=len(trunk) and (dx,dz)==trunk[dy-1]:return m[tree+'_log']
            if result in self._plant_states:
                for layer,cx,cz,radius in crown:
                    if dy==layer and _inside_crown(dx-cx,dz-cz,radius):
                        result=m[tree+'_leaves']
                        break
        return result

    def _carve(self, chunk, cx, cz, bottom, heights, kinds, column):
        deep = {}
        low = chunk.min_y
        for passage in self._region(cx*16,cz*16):
            for x,z,start,end in passage.columns(cx*16%64,cz*16%64):
                i = z*16+x
                h = heights[i]
                start = max(low+1,start)
                end = min(end, h if h > self.sea_level+2 else h-4)
                if start > end:
                    continue
                if end == h:
                    # Trees are placed later. Remove any plant rooted here.
                    _, plant_height = self._decor(cx*16+x,cz*16+z,h,kinds[i])
                    end += plant_height
                if end >= bottom:
                    column(x,z,max(bottom,start),end,self._codes['air'])
                while start < bottom and start <= end:
                    si,ly = divmod(start-low,16)
                    count = min(16-ly,end-start+1)
                    section = deep.get(si)
                    if section is None:
                        section = deep[si] = bytearray(4096)
                        if si == 0:
                            section[:256] = b'\1'*256
                    at = (ly*16+z)*16+x
                    section[at:at+256*count:256] = b'\2'*count
                    start += count
        for si, section in deep.items():
            rock = self.geology['deepslate'] if low + 16*si < self.rock_boundary else self.materials['stone']
            chunk.set_section(si,(rock,self.materials['bedrock'],0),section)

    def generate(self,cx,cz,encoder):
        self._validate(encoder);low,high=encoder.min_y,encoder.min_y+encoder.height-1;m=self.materials;codes=self._codes
        x0,z0=cx*16,cz*16
        continental=self._grid(cx,cz,512,101);coarse=self._grid(cx,cz,64,1);detail=self._grid(cx,cz,16,2)
        rivers=self._grid(cx,cz,128,104);heat=self._grid(cx,cz,256,105);moisture=self._grid(cx,cz,256,106)
        heights=[self._height(continental[i],coarse[i],detail[i],rivers[i]) for i in range(256)]
        kinds=[self._kind(heights[i],heat[i],moisture[i],rivers[i],continental[i]) for i in range(256)]
        chunk=ChunkBlocks(low,encoder.height);floor=max(0,(min(heights)-4-low)//16);bottom=low+floor*16;raw={}
        for si in range(floor):
            rock = self.geology['deepslate'] if low + 16*si < self.rock_boundary else m['stone']
            chunk.fill_section(si,rock)
        if floor:
            base=bytearray(4096);base[:256]=b'\1'*256
            rock = self.geology['deepslate'] if low < self.rock_boundary else m['stone']
            chunk.set_section(0,(rock,m['bedrock']),base)
        def data(si):
            result=raw.get(si)
            if result is None:result=raw[si]=bytearray(4096)
            return result
        def column(x,z,start,end,code):
            start=max(start,bottom);end=min(end,high)
            while start<=end:
                si,ly=divmod(start-low,16);count=min(16-ly,end-start+1);at=(ly*16+z)*16+x
                data(si)[at:at+count*256:256]=self._runs[code][:count];start+=count
        def put(x,y,z,code,air=False):
            if not(0<=x<16 and 0<=z<16 and bottom<=y<=high):return
            si,ly=divmod(y-low,16);section=data(si);at=(ly*16+z)*16+x
            if not air or section[at] in self._plant_codes:section[at]=code
        def nearby_height(wx,wz):
            lx,lz=wx-x0,wz-z0
            return heights[lz*16+lx] if 0<=lx<16 and 0<=lz<16 else self.height_at(wx,wz)
        for z in range(16):
            for x in range(16):
                i=z*16+x;wx,wz=x0+x,z0+z;h,kind=heights[i],kinds[i];surface=self._surface(wx,wz,h,kind)
                soil=self._soil(h,kind)
                column(x,z,bottom,h-4,codes['stone']);column(x,z,h-3,h,codes[soil]);put(x,h,z,codes[surface])
                if kind==DESERT:put(x,h-4,z,codes['sandstone'])
                column(x,z,h+1,self.sea_level,codes['water'])
                if h==self.sea_level or kind==SWAMP:
                    plant=self._shore_plant(wx,wz,h,kind,surface,nearby_height)
                    if plant is not None:
                        name,start,count=plant
                        column(x,z,start,start+count-1,codes[name])
                else:
                    decor,height=self._decor(wx,wz,h,kind)
                    if decor:column(x,z,h+1,h+height,codes[decor])
        if self.caves:
            self._carve(chunk,cx,cz,bottom,heights,kinds,column)
        if self.surface_details:
            detail = self._surface_detail(cx >> 1, cz >> 1)
            if detail is not None:
                for dx, dz in detail.columns:
                    wx, wz = detail.x + dx, detail.z + dz
                    x, z = wx - x0, wz - z0
                    if 0 <= x < 16 and 0 <= z < 16:
                        ground = heights[z * 16 + x]
                        stack = detail.stack(self, wx, wz, ground)
                        if stack is not None:
                            for y, code in enumerate(stack, ground + 1):
                                put(x, y, z, code)
        for tx,tz,base,tree,(trunk,crown) in self._trees(x0,x0+15,z0,z0+15):
            x,z=tx-x0,tz-z0
            leaves,log=codes[tree+'_leaves'],codes[tree+'_log']
            for dy,ox,oz,radius in crown:
                y=base+dy
                for dx,dz in _crown_offsets(radius):
                    lx,lz=x+ox+dx,z+oz+dz
                    if 0<=lx<16 and 0<=lz<16 and y>heights[lz*16+lx]:
                        put(lx,y,lz,leaves,True)
            for dy,(dx,dz) in enumerate(trunk,1):
                lx,lz,y=x+dx,z+dz,base+dy
                if 0<=lx<16 and 0<=lz<16 and y>heights[lz*16+lx]:
                    put(lx,y,lz,log)
        if not floor:data(0)[:256]=self._runs[codes['bedrock']][:1]*256
        for si,section in raw.items():chunk.set_section(si,self._palette,section,fluid_states=(m['water'],))
        geology.decorate(self,chunk,cx,cz)
        if self.caves:
            self._region(x0,z0)
            hosts = (m['stone'],self.geology['deepslate'])
            for px,py,pz,rock in self._deposits:
                lx, lz = px-x0%64, pz-z0%64
                for x in range(max(0,lx-4),min(15,lx+4)+1):
                    for z in range(max(0,lz-4),min(15,lz+4)+1):
                        half = cave_shapes.seam_half_height(x-lx,z-lz)
                        for y in range(max(low+1,py-half),min(high,py+half)+1):
                            if chunk.get_block(x,y,z) in hosts:chunk.set_block(x,y,z,rock)
        biome_cells=[]
        for z in (2,6,10,14):
            for x in (2,6,10,14):biome_cells.append(encoder.biome_ids['minecraft:'+_BIOMES[kinds[z*16+x]]])
        chunk.set_biomes(BiomeSection(biome_cells*4));return chunk
