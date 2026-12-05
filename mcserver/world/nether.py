"""Deterministic Nether caverns built from column spans and local decorations."""
from dataclasses import dataclass
from functools import lru_cache
import sys
from types import MappingProxyType

from ..cache import ByteCache
from ..interaction_data import interaction_data
from .biomes import BiomeSection
from .blocks import ChunkBlocks
from .noise import lattice_chunk, lattice_sample
from . import nether_fortress
from .nether_features import CRIMSON, WARPED, WASTES, VALLEY, DELTAS, Decoration


BIOMES = ('nether_wastes', 'soul_sand_valley', 'crimson_forest', 'warped_forest', 'basalt_deltas')
_NAMES = (
    'air', 'netherrack', 'bedrock', 'lava', 'falling_lava', 'magma_block', 'gravel', 'basalt', 'blackstone',
    'soul_sand', 'soul_soil', 'crimson_nylium', 'warped_nylium', 'nether_quartz_ore', 'nether_gold_ore',
    'ancient_debris', 'red_mushroom', 'brown_mushroom', 'crimson_roots', 'warped_roots', 'crimson_fungus',
    'warped_fungus', 'nether_sprouts', 'crimson_stem', 'warped_stem', 'nether_wart_block', 'warped_wart_block',
    'shroomlight', 'weeping_vines', 'weeping_vines_plant', 'twisting_vines', 'glowstone', 'bone_block',
    'bone_x', 'bone_z', 'soul_fire',
)
_CODES = {name: code for code, name in enumerate(_NAMES)}
_AIR, _ROCK, _BEDROCK, _LAVA = range(4)
_BEDROCK_ROOF = 127
_VOLUME = (_BEDROCK_ROOF + 1) * 256
_FLOOR_LAYER = bytes((_BEDROCK,)) * 256


@lru_cache(maxsize=1)
def _vertical_runs():
    return tuple(bytes((code,))*128 for code in range(len(_NAMES)))


@lru_cache(maxsize=1)
def _palette():
    blocks = interaction_data().by_name
    states = {name: blocks[name].default for name in _NAMES if name not in ('falling_lava', 'bone_x', 'bone_z')}
    states['falling_lava'] = blocks['lava'].state(level=8)
    states['bone_x'] = blocks['bone_block'].state(axis='x')
    states['bone_z'] = blocks['bone_block'].state(axis='z')
    return MappingProxyType(states), tuple(states[name] for name in _NAMES)


@dataclass(frozen=True, slots=True)
class _Columns:
    floor: bytes
    roof: bytes
    cap: bytes
    crust: bytes
    ledge: bytes
    tunnel: bytes
    biomes: bytes

    @property
    def byte_size(self):
        fields = self.floor,self.roof,self.cap,self.crust,self.ledge,self.tunnel,self.biomes
        return sys.getsizeof(self) + sum(map(sys.getsizeof,fields))

    def column(self, x, z):
        index = z*16+x
        return (self.floor[index],self.roof[index],self.cap[index],self.crust[index],self.ledge[index],
                self.tunnel[index],self.biomes[z//4*4+x//4])


class NetherGenerator:
    """Generate a seeded, horizontally sampled Nether with bounded immutable column metadata."""
    is_flat = False
    sea_level = 32
    __slots__ = ('_seed', 'structures', 'materials', '_states', '_fluid_states', '_samples')

    def __init__(self, seed=42, *, sample_cache_bytes=16*1024, sample_cache_entries=8, structures=True):
        if type(seed) is not int:
            raise ValueError('seed must be an integer')
        if any(type(value) is not int or value < 0 for value in (sample_cache_bytes, sample_cache_entries)):
            raise ValueError('nonnegative column cache bounds required')
        self._seed = seed & 0xffffffff
        self.structures = bool(structures)
        self.materials, self._states = _palette()
        self._fluid_states = (self.materials['lava'], self.materials['falling_lava'])
        self._samples = ByteCache(sample_cache_bytes,sample_cache_entries) if sample_cache_bytes and sample_cache_entries else None

    @property
    def seed(self):
        return self._seed

    @staticmethod
    def _validate(encoder):
        if encoder.dimension != 'minecraft:the_nether' or encoder.min_y != 0 or encoder.height < 128:
            raise ValueError('NetherGenerator requires the 26.1 Nether dimension')

    def _hash(self,x,z,salt):
        value = (x*374761393 + z*668265263 + self.seed*1274126177 + salt*1442695041) & 0xffffffff
        value = ((value ^ (value >> 13))*1274126177) & 0xffffffff
        return value ^ (value >> 16)

    def _noise(self,x,z,scale,salt):
        return lattice_sample(self._hash,x,z,scale,salt)

    def _biome(self,x,z):
        variety = self._noise(x,z,128,314)
        if variety < 352:
            return VALLEY
        if variety >= 674:
            return DELTAS
        forest = self._noise(x,z,96,315)
        return WARPED if forest < 403 else CRIMSON if forest >= 575 else WASTES

    def biome_at(self,x,z):
        return BIOMES[self._biome(x//4*4+2,z//4*4+2)]

    def get_biome(self,x,y,z,encoder):
        self._validate(encoder)
        return encoder.biome_ids['minecraft:'+self.biome_at(x,z)]

    def _column_shape(self,x,z,wide,relief,hang,biome,pillar):
        floor = 15 + wide*45//1024 + relief*10//1024
        roof = 91 + hang*28//1024 - relief//256
        ledge = 0
        if biome == VALLEY:
            floor -= 4
        elif biome == DELTAS:
            floor += (relief-512)//104
            roof -= 7
        if pillar is not None:
            px,pz = pillar
            radius_sq = (x-px)**2+(z-pz)**2
            if radius_sq <= 4:
                floor = roof-1
            elif radius_sq <= 25:
                bump = 26-radius_sq
                floor += bump
                roof -= bump//2
            if 4<radius_sq<=42:
                top = 70 + hang//160 + (radius_sq<=14)
                if floor+6<=top<=roof-4:
                    ledge = top
        floor = min(floor,roof-1)
        shoreline = floor < self.sea_level+2
        if shoreline:
            cap = _CODES['magma_block'] if relief > 625 else _ROCK
        elif biome == VALLEY:
            cap = _CODES['soul_sand' if relief < 540 else 'soul_soil']
        elif biome in (CRIMSON,WARPED):
            cap = _CODES['crimson_nylium' if biome == CRIMSON else 'warped_nylium']
        elif biome == DELTAS:
            cap = _CODES['basalt' if relief < 552 else 'blackstone']
        else:
            cap = _CODES['gravel'] if floor < self.sea_level+7 and relief > 515 else _ROCK
        crust = cap if biome in (VALLEY,DELTAS) and not shoreline else _ROCK
        # A second band of passages winds through the rock below dry floors.
        distance = abs(relief-512)
        start = self.sea_level + 2 + hang//256
        length = min(9-distance//12,floor-2-start)
        tunnel = ((start-self.sea_level)<<4) | length if length>0 and roof-floor>=7 else 0
        return floor,roof,cap,crust,ledge,tunnel

    def _pillar(self,gx,gz):
        roll = self._hash(gx,gz,316)
        if roll & 3 == 0:
            return gx*32+7+(roll>>5)%18,gz*32+7+(roll>>17)%18
        return None

    def _columns(self,cx,cz):
        cache = self._samples
        key = cx,cz
        if cache is not None and (ready := cache.get(key)) is not None:
            return ready
        wide = lattice_chunk(self._hash,cx,cz,64,310)
        relief = lattice_chunk(self._hash,cx,cz,16,311)
        hang = lattice_chunk(self._hash,cx,cz,64,312)
        x0,z0 = cx*16,cz*16
        biomes = bytes(self._biome(x0+x,z0+z) for z in (2,6,10,14) for x in (2,6,10,14))
        pillar = self._pillar(cx//2,cz//2)
        floor, roof, cap, crust, ledge, tunnel = (bytearray(256) for _ in range(6))
        for z in range(16):
            for x in range(16):
                index = z*16+x
                floor[index],roof[index],cap[index],crust[index],ledge[index],tunnel[index] = self._column_shape(
                    x0+x,z0+z,wide[index],relief[index],hang[index],biomes[z//4*4+x//4],pillar)
        result = _Columns(bytes(floor),bytes(roof),bytes(cap),bytes(crust),bytes(ledge),bytes(tunnel),biomes)
        if cache is not None:
            cache.put(key,result,result.byte_size+sys.getsizeof(key)+2*sys.getsizeof(0))
        return result

    def _column(self,x,z):
        cx,lx = divmod(x,16)
        cz,lz = divmod(z,16)
        cache = self._samples
        if cache is not None and (columns := cache.get((cx,cz))) is not None:
            return columns.column(lx,lz)
        kind = self._biome(x//4*4+2,z//4*4+2)
        return (*self._column_shape(x,z,self._noise(x,z,64,310),self._noise(x,z,16,311),self._noise(x,z,64,312),
                                    kind,self._pillar(cx//2,cz//2)),kind)

    def _ground(self,kind,roll):
        chance = (roll>>10)&31
        if kind == CRIMSON and chance < 8:
            return _CODES['crimson_fungus' if chance == 0 else 'crimson_roots']
        if kind == WARPED and chance < 9:
            return _CODES[('warped_fungus','twisting_vines','nether_sprouts','warped_roots')[min(chance,3)]]
        if kind == VALLEY and chance < 2:
            return _CODES['soul_fire' if chance == 0 else 'crimson_roots']
        if kind in (WASTES,DELTAS) and chance == 0:
            return _CODES['brown_mushroom' if roll&16 else 'red_mushroom']
        return _AIR

    def _ore(self,x,z):
        gx,lx = divmod(x,8)
        gz,lz = divmod(z,8)
        roll = self._hash(gx,gz,318)
        distance = abs(lx-1-((roll>>5)%6))+abs(lz-1-((roll>>11)%6))
        if roll&15 == 0:
            return (8+((roll>>17)%17),_CODES['ancient_debris']) if distance == 0 else (0,_AIR)
        if distance <= 1:
            return 6+((roll>>17)%117),_CODES['nether_gold_ore' if roll&3 == 1 else 'nether_quartz_ore']
        return 0,_AIR

    def _features(self,x0,z0,x1,z1):
        for spacing,reach,salt in ((10,3,320),(16,2,321)):
            for cz in range((z0-reach)//spacing,(z1+reach)//spacing+1):
                for cx in range((x0-reach)//spacing,(x1+reach)//spacing+1):
                    roll = self._hash(cx,cz,salt)
                    x = cx*spacing+1+(roll>>5)%(spacing-2)
                    z = cz*spacing+1+(roll>>10)%(spacing-2)
                    if not (x0-reach<=x<=x1+reach and z0-reach<=z<=z1+reach):
                        continue
                    if (roll&3)==3:
                        continue
                    floor,roof,_,_,ledge,_,kind = self._column(x,z)
                    if spacing == 16:
                        if roof-floor >= 12:
                            name = 'lava' if roll&7 == 0 else 'glowstone'
                            height = (2+(roll>>20)%3) if name == 'glowstone' else roof-max(floor+1,ledge+1,self.sea_level)
                            if height:
                                yield Decoration(x,z,roof-1,name,height,roll)
                    elif floor >= self.sea_level and roof-floor >= 12:
                        if kind in (CRIMSON,WARPED):
                            yield Decoration(x,z,floor,'crimson' if kind==CRIMSON else 'warped',5+(roll>>20)%5,roll)
                        elif kind == DELTAS:
                            yield Decoration(x,z,floor,'basalt',3+(roll>>20)%8,roll)
                        elif kind == VALLEY and roll&7==0:
                            yield Decoration(x,z,floor,'fossil',4,roll)

    def get_block(self,x,y,z,encoder):
        self._validate(encoder)
        states = self._states
        if not 0 <= y <= _BEDROCK_ROOF:
            return 0
        if self.structures and (fort_state := nether_fortress.block_at(self, x, y, z)) is not None:
            return fort_state
        if y in (0,_BEDROCK_ROOF):
            return states[_BEDROCK]
        roll = self._hash(x,z,317)
        if y <= (roll&3) or y >= _BEDROCK_ROOF-((roll>>3)&3):
            return states[_BEDROCK]
        floor,roof,cap,crust,ledge,tunnel,kind = self._column(x,z)
        if ledge and ledge-2<=y<=ledge:
            return states[_ROCK]
        if tunnel:
            start = self.sea_level + (tunnel>>4)
            if start<=y<start+(tunnel&15):
                return 0
        if y <= floor or y >= roof:
            # Veins replace only stone at least two blocks below a surface.
            if y < floor-2 or y > roof+2:
                level,code = self._ore(x,z)
                if y == level:
                    return states[code]
            return states[cap if y==floor else crust if floor-2<=y<floor else _ROCK]
        if y < self.sea_level:
            return states[_LAVA]
        result = self._ground(kind,roll) if y==floor+1 and self.sea_level<=floor else _AIR
        for feature in self._features(x,z,x,z):
            for start,end,code in feature.spans(x,z,_CODES):
                if start <= y < end:
                    result = code
        return states[result]

    def portal_floor(self,x,z,encoder):
        """Return a dry cavern floor to try, leaving final clearance checks to the world."""
        self._validate(encoder)
        floor,roof,cap,_,_,_,_ = self._column(x,z)
        if self.sea_level <= floor and roof-floor >= 7 and cap != _CODES['magma_block']:
            return floor
        return None

    def find_dry_spawn(self,encoder,x=0,z=0,*,radius=48):
        self._validate(encoder)
        if any(type(value) is not int for value in (x,z,radius)) or not 0<=radius<=128:
            raise ValueError('integer spawn coordinates and radius 0..128 required')
        support = interaction_data().supports
        rings = (*range(min(9,radius+1)),*range(12,radius+1,4))
        for ring in rings:
            step = 1 if ring<=8 else 4
            for dx in range(-ring,ring+1,step):
                for dz in range(-ring,ring+1,step):
                    if max(abs(dx),abs(dz)) != ring:
                        continue
                    wx,wz = x+dx,z+dz
                    floor = self.portal_floor(wx,wz,encoder)
                    if floor is not None and all(not self.get_block(wx,y,wz,encoder) for y in (floor+1,floor+2)):
                        if support(self.get_block(wx,floor,wz,encoder),1):
                            return wx+.5,float(floor+1),wz+.5
        return None

    def generate(self,cx,cz,encoder):
        self._validate(encoder)
        columns = self._columns(cx,cz)
        chunk = ChunkBlocks(0,encoder.height)
        raw = bytearray(_VOLUME)
        raw[:256] = raw[-256:] = _FLOOR_LAYER
        runs = _vertical_runs()
        x0,z0 = cx*16,cz*16

        def span(i,start,end,code):
            if end>start:
                raw[start*256+i:end*256+i:256] = runs[code][:end-start]

        for z in range(16):
            for x in range(16):
                i = z*16+x
                floor,roof,cap,crust,ledge,tunnel,kind = columns.column(x,z)
                roll = self._hash(x0+x,z0+z,317)
                span(i,1,floor,_ROCK)
                span(i,floor-2,floor,crust)
                raw[floor*256+i] = cap
                span(i,roof,_BEDROCK_ROOF,_ROCK)
                span(i,floor+1,self.sea_level,_LAVA)
                level,ore = self._ore(x0+x,z0+z)
                if ore and (level<floor-2 or level>roof+2):
                    raw[level*256+i] = ore
                if ledge:
                    span(i,ledge-2,ledge+1,_ROCK)
                if tunnel:
                    start = self.sea_level + (tunnel>>4)
                    span(i,start,start+(tunnel&15),_AIR)
                span(i,1,1+(roll&3),_BEDROCK)
                span(i,_BEDROCK_ROOF-((roll>>3)&3),_BEDROCK_ROOF,_BEDROCK)
                if self.sea_level <= floor and floor+1<roof:
                    raw[(floor+1)*256+i] = self._ground(kind,roll)
        for feature in self._features(x0,z0,x0+15,z0+15):
            for z in range(max(0,feature.z-z0-3),min(15,feature.z-z0+3)+1):
                for x in range(max(0,feature.x-x0-3),min(15,feature.x-x0+3)+1):
                    i = z*16+x
                    bottom = max(columns.floor[i]+1,self.sea_level)
                    for start,end,code in feature.spans(x0+x,z0+z,_CODES):
                        start,end = max(start,bottom),min(end,columns.roof[i])
                        ledge = columns.ledge[i]
                        if ledge:
                            span(i,start,min(end,ledge-2),code)
                            start = max(start,ledge+1)
                        span(i,start,end,code)
        for si in range((_BEDROCK_ROOF+1)//16):
            section = raw[si*4096:(si+1)*4096]
            if section.count(0) != 4096:
                chunk.set_section(si,self._states,section,fluid_states=self._fluid_states)
        if self.structures:
            nether_fortress.decorate_chunk(self, chunk, cx, cz)
        biome_ids = [encoder.biome_ids['minecraft:'+BIOMES[kind]] for kind in columns.biomes]
        chunk.set_biomes(BiomeSection(biome_ids*4))
        return chunk
