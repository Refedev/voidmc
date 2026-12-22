"""Fast decorated terrain: shared 2D lattice samples, bulk columns, 21 biomes, caves & bee nests."""
from functools import lru_cache
import json
from pathlib import Path
import sys
from types import MappingProxyType

from ..cache import ByteCache
from ..interaction_data import interaction_data
from .blocks import ChunkBlocks
from .biomes import BiomeSection
from .noise import lattice_chunk, lattice_sample
from . import aquatic, caves as cave_shapes, geology, structures, surface_details

_BIOMES = (
    'plains', 'forest', 'desert', 'taiga', 'snowy_plains', 'beach', 'ocean', 'river',
    'stony_peaks', 'birch_forest', 'savanna', 'swamp',
    'jungle', 'flower_forest', 'cherry_grove', 'meadow', 'dark_forest', 'badlands',
    'warm_ocean', 'cold_ocean', 'mushroom_fields',
)
PLAIN, FOREST, DESERT, TAIGA, SNOW, BEACH, OCEAN, RIVER, ROCK, BIRCH, SAVANNA, SWAMP = range(12)
JUNGLE, FLOWER_FOREST, CHERRY, MEADOW, DARK_FOREST, BADLANDS, WARM_OCEAN, COLD_OCEAN, MUSHROOM = range(12, 21)

_SUBMERGED = frozenset((OCEAN, COLD_OCEAN, WARM_OCEAN, RIVER))
_PLANTS = (
    'air', 'short_grass', 'poppy', 'dandelion', 'fern', 'dead_bush', 'snow',
    'short_dry_grass', 'tall_dry_grass', 'pink_petals', 'wildflowers',
    'allium', 'cornflower', 'oxeye_daisy', 'azure_bluet', 'lily_of_the_valley',
)
_CANE_SOILS = frozenset(('sand', 'red_sand', 'grass_block', 'mud'))
_CARDINAL = ((1, 0), (0, 1), (-1, 0), (0, -1))
_BEE_NEST_DIRS = (
    (0, -1, 'bee_nest_n'),
    (0, 1, 'bee_nest_s'),
    (1, 0, 'bee_nest_e'),
    (-1, 0, 'bee_nest_w'),
)
_FLOWER_CHOICES = ('poppy', 'dandelion', 'allium', 'cornflower', 'oxeye_daisy', 'azure_bluet', 'lily_of_the_valley')
_TREE_REACH = 4
_DETAIL_HEIGHT = 4  # Three rock layers and one optional cover.


def _inside_crown(x, z, radius):
    x, z = abs(x), abs(z)
    return x <= radius and z <= radius and not (radius and x == z == radius)


@lru_cache(maxsize=4)
def _crown_offsets(radius):
    return tuple(
        (x, z)
        for z in range(-radius, radius + 1)
        for x in range(-radius, radius + 1)
        if _inside_crown(x, z, radius)
    )


@lru_cache(maxsize=48)
def _tree_layout(tree, height, direction):
    if tree == 'acacia':
        dx, dz = _CARDINAL[direction]
        trunk = ((0, 0),) * (height - 2) + ((dx, dz), (2 * dx, 2 * dz))
        crown = ((height - 1, dx, dz, 1), (height, 2 * dx, 2 * dz, 2), (height + 1, 2 * dx, 2 * dz, 1))
    elif tree == 'spruce':
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((2, 1, 2, 1, 1, 0), height - 4))
    elif tree == 'swamp_oak':
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((3, 3, 2, 1), height - 2))
    elif tree == 'dark_oak':
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((3, 3, 2, 1), height - 3))
    elif tree == 'cherry':
        dx, dz = _CARDINAL[direction]
        trunk = ((0, 0),) * (height - 1) + ((dx, dz),)
        crown = ((height - 1, dx, dz, 2), (height, dx, dz, 3), (height + 1, dx, dz, 2), (height + 2, dx, dz, 1))
    elif tree == 'jungle':
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((3, 3, 2, 1), height - 3))
    else:
        trunk = ((0, 0),) * height
        crown = tuple((y, 0, 0, radius) for y, radius in enumerate((2, 2, 1, 1), height - 2))
    return trunk, crown


@lru_cache(maxsize=1)
def _terrain_tables():
    raw = json.loads((Path(__file__).parents[1] / 'data/worldgen.json').read_text(encoding='utf-8'))
    materials = dict(raw['materials'])
    b = interaction_data().by_name
    extra_blocks = {
        'lava': b['lava'].default,
        'jungle_log': b['jungle_log'].state(axis='y'),
        'jungle_leaves': b['jungle_leaves'].default,
        'cherry_log': b['cherry_log'].state(axis='y'),
        'cherry_leaves': b['cherry_leaves'].default,
        'dark_oak_log': b['dark_oak_log'].state(axis='y'),
        'dark_oak_leaves': b['dark_oak_leaves'].default,
        'bee_nest_n': b['bee_nest'].state(facing='north', honey_level=1),
        'bee_nest_s': b['bee_nest'].state(facing='south', honey_level=1),
        'bee_nest_e': b['bee_nest'].state(facing='east', honey_level=1),
        'bee_nest_w': b['bee_nest'].state(facing='west', honey_level=1),
        'pink_petals': b['pink_petals'].state(facing='north', flower_amount=2),
        'wildflowers': b['wildflowers'].state(facing='north', flower_amount=2),
        'allium': b['allium'].default,
        'cornflower': b['cornflower'].default,
        'oxeye_daisy': b['oxeye_daisy'].default,
        'azure_bluet': b['azure_bluet'].default,
        'lily_of_the_valley': b['lily_of_the_valley'].default,
        'red_sand': b['red_sand'].default,
        'terracotta': b['terracotta'].default,
        'orange_terracotta': b['orange_terracotta'].default,
        'yellow_terracotta': b['yellow_terracotta'].default,
        'mycelium': b['mycelium'].default,
        'melon': b['melon'].default,
        'bamboo': b['bamboo'].default,
    }
    materials.update(extra_blocks)
    fluid_states = aquatic.add_materials(materials, b)
    codes = {name: index for index, name in enumerate(materials)}
    palette = tuple(materials.values())
    runs = tuple(bytes((index,)) * 16 for index in range(len(palette)))
    plant_codes = frozenset(codes[name] for name in _PLANTS)
    plant_states = frozenset(materials[name] for name in _PLANTS)
    return (
        MappingProxyType(materials),
        MappingProxyType(raw['geology']),
        palette,
        MappingProxyType(codes),
        runs,
        plant_codes,
        plant_states,
        fluid_states,
        aquatic.Beds(codes),
    )


class _CaveColumn:
    """Single-column view for the same decorators used by chunk generation."""

    __slots__ = ('generator', 'x', 'z', 'encoder', 'h', 'kind', 'writes', 'min_y', 'height')

    def __init__(self, generator, x, z, encoder, h, kind):
        self.generator, self.x, self.z = generator, x, z
        self.encoder, self.min_y, self.height = encoder, encoder.min_y, encoder.height
        self.h, self.kind = h, kind
        self.writes = {}

    def __getitem__(self, index):
        # The decorator only visits the requested column.
        return self.h

    def __iter__(self):
        # Only a geode or shaft needs the lowest surface in this chunk.
        return iter(self.generator._heights(self.x >> 4, self.z >> 4))

    def get_block(self, lx, y, lz):
        if lx != self.x & 15 or lz != self.z & 15:
            # Shaft bridges only depend on the block directly below them.
            return 0
        if y in self.writes:
            return self.writes[y]
        return self.generator._ground_block(self.x, y, self.z, self.encoder, self.h, self.kind)

    def set_block(self, lx, y, lz, state, *, fluid=False):
        if lx == self.x & 15 and lz == self.z & 15:
            self.writes[y] = state


@lru_cache(maxsize=1)
def _rock_hash_lanes():
    """One 64-bit lane per X/Z in section order, shared by all landscapes."""
    ones = sum(1 << (i * 64) for i in range(256))
    offsets = sum((((i & 15) * 374761393 + (i >> 4) * 668265263) & 0xFFFFFFFF)
                  << (i * 64) for i in range(256))
    return ones, offsets, ones * 0xFFFFFFFF, ones * 0x3FFFFFFF


class LandscapeGenerator:
    is_flat = False
    __slots__ = (
        '__weakref__',
        '_seed', '_sea_level', 'materials', 'geology', 'rock_boundary',
        '_palette', '_codes', '_runs', '_plant_codes', '_plant_states', '_fluid_states', '_beds',
        '_samples', 'sample_cache_bytes', 'sample_cache_entries',
        'caves', '_cave_key', '_passages', '_deposits',
        'surface_details', '_detail_cell', '_detail', 'structures',
    )

    def __init__(
        self,
        seed=42,
        sea_level=62,
        *,
        caves=True,
        surface_details=True,
        structures=True,
        sample_cache_bytes=16 * 1024,
        sample_cache_entries=128,
    ):
        if type(seed) is not int or type(sea_level) is not int:
            raise ValueError('integer seed and sea level required')
        if any(type(v) is not int or v < 0 for v in (sample_cache_bytes, sample_cache_entries)):
            raise ValueError('nonnegative sample cache bounds required')
        self.caves = caves
        self.surface_details = surface_details
        self.structures = structures
        self._samples = None
        self.seed = seed
        self.sea_level = sea_level
        (
            self.materials,
            self.geology,
            self._palette,
            self._codes,
            self._runs,
            self._plant_codes,
            self._plant_states,
            self._fluid_states,
            self._beds,
        ) = _terrain_tables()
        self.sample_cache_bytes = sample_cache_bytes
        self.sample_cache_entries = sample_cache_entries

    @property
    def seed(self):
        return self._seed

    @seed.setter
    def seed(self, value):
        if type(value) is not int:
            raise ValueError('integer seed required')
        self._seed = value & 0xFFFFFFFF
        self._cave_key, self._passages, self._deposits = None, (), ()
        self._detail_cell = self._detail = None
        self._samples = None

    @property
    def sea_level(self):
        return self._sea_level

    @sea_level.setter
    def sea_level(self, value):
        if type(value) is not int:
            raise ValueError('integer sea level required')
        self._sea_level = value
        self._cave_key, self._passages, self._deposits = None, (), ()
        self._detail_cell = self._detail = None
        self.rock_boundary = ((value - 62) // 16) * 16
        self._samples = None

    def _hash(self, x, z, salt=0):
        n = (x * 374761393 + z * 668265263 + self.seed * 1274126177 + salt * 1442695041) & 0xFFFFFFFF
        n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
        return n ^ (n >> 16)

    def _rock_samples(self, x0, z0, salt, *, bedrock=False):
        """256 low hash bytes, or exact hash % 5 for the bedrock gradient."""
        if type(self)._hash is not LandscapeGenerator._hash:
            # A custom terrain hash must still agree with single-block queries.
            return bytes((self._hash(x0+x, z0+z, salt) % (5 if bedrock else 256))
                         for z in range(16) for x in range(16))
        ones, offsets, mask32, mask30 = _rock_hash_lanes()
        origin = (x0 * 374761393 + z0 * 668265263 + self.seed * 1274126177
                  + salt * 1442695041) & 0xFFFFFFFF
        # Match _hash. Each product fits in 64 bits. Mask out bits from the
        # next lane after right shifts, before using the result again.
        n = (offsets + ones * origin) & mask32
        n = (((n ^ (n >> 13)) & mask32) * 1274126177) & mask32
        n = (n ^ (n >> 16)) & mask32
        if bedrock:
            # ceil(2**34 / 5) gives exact division for unsigned 32-bit n.
            # Quotients fit in 30 bits, the two higher bits are the next lane.
            quotient = ((n * 0xCCCCCCCD) >> 34) & mask30
            n -= quotient * 5
        return n.to_bytes(256 * 8, 'little')[::8]

    def _noise(self, x, z, scale, salt):
        return lattice_sample(self._hash, x, z, scale, salt)

    def _grid(self, cx, cz, scale, salt):
        return lattice_chunk(self._hash, cx, cz, scale, salt)

    def _height(self, continental, coarse, detail, river):
        h = self.sea_level - 10 + continental * 12 // 1024 + coarse * 25 // 1024 + detail * 4 // 1024
        distance = abs(river - 512)
        if distance < 24:
            h = min(h, self.sea_level - 3 + distance * distance // 128)
        elif distance < 48 and h > self.sea_level + 1:
            h = self.sea_level + 1 + (distance - 24) * (h - self.sea_level - 1) // 24
        return h

    def height_at(self, x, z):
        return self._height(
            self._noise(x, z, 512, 101),
            self._noise(x, z, 64, 1),
            self._noise(x, z, 16, 2),
            self._noise(x, z, 128, 104),
        )

    def _kind(self, h, heat, moisture, river, continental):
        sea = self.sea_level
        if continental < 145 and h > sea + 1 and moisture > 450:
            return MUSHROOM
        if sea - 3 <= h <= sea + 2 and moisture >= 620 and 380 <= heat <= 790 and continental >= 310:
            return SWAMP
        if h < sea - 1:
            if abs(river - 512) < 24 and continental > 384:
                return RIVER
            if heat > 640:
                return WARM_OCEAN
            if heat < 370:
                return COLD_OCEAN
            return OCEAN
        if h <= sea + 1:
            return BEACH
        if h > sea + 22:
            return ROCK
        if h >= sea + 15:
            if 380 <= heat <= 620 and moisture > 560:
                return CHERRY
            if moisture < 560 and heat >= 330:
                return MEADOW
        if heat > 760 and moisture < 360:
            return BADLANDS
        if heat < 330:
            return SNOW
        if heat > 675:
            if moisture < 500:
                return DESERT
            if moisture < 640:
                return SAVANNA
            return JUNGLE
        if heat < 480 and moisture > 580:
            return TAIGA
        if moisture > 740:
            return DARK_FOREST
        if moisture > 640:
            if 500 <= heat <= 620 and moisture < 710:
                return FLOWER_FOREST
            return FOREST
        if moisture > 530:
            return BIRCH
        return PLAIN

    def _column(self, x, z):
        cache = self._samples
        if cache is None and self.sample_cache_bytes and self.sample_cache_entries:
            cache = self._samples = ByteCache(self.sample_cache_bytes, self.sample_cache_entries)
        key = (x, z)
        if cache is not None:
            value = cache.get(key)
            if value is not None:
                return value
        continental = self._noise(x, z, 512, 101)
        river = self._noise(x, z, 128, 104)
        h = self._height(continental, self._noise(x, z, 64, 1), self._noise(x, z, 16, 2), river)
        value = (h, self._kind(h, self._noise(x, z, 256, 105), self._noise(x, z, 256, 106), river, continental))
        if cache is not None:
            cache.put(key, value, sys.getsizeof(key) + sys.getsizeof(value) + 4 * sys.getsizeof(0))
        return value

    def biome_at(self, x, z):
        return _BIOMES[self._column(x, z)[1]]

    def get_biome(self, x, y, z, encoder):
        name = self.biome_at((x // 4) * 4 + 2, (z // 4) * 4 + 2)
        return encoder.biome_ids['minecraft:' + name]

    def _region(self, x, z):
        key = (x // 64, z // 64)
        if self._cave_key != key:
            self._passages, self._deposits = cave_shapes.region(self, *key)
            self._cave_key = key
        return self._passages

    def _carved(self, x, y, z, ground=None):
        if not self.caves:
            return False
        if y < self._sea_level - 126 or y > self._sea_level + 36:
            return False
        if ground is not None:
            max_y = ground - 4 if ground <= self._sea_level + 2 else ground
            if y > max_y:
                return False
        if cave_shapes.noise_carved_at(self._seed, self._sea_level, x, y, z):
            return True
        lx, lz = x % 64, z % 64
        for passage in self._region(x, z):
            if passage.contains(lx, y, lz):
                return True
        return False

    def spawn(self, x=0, z=0):
        ground = y = self.height_at(x, z)
        while self._carved(x, y, z, ground):
            y -= 1
        if self.surface_details and y == ground and ground > self.sea_level:
            stack = self._detail_stack(x, z, ground)
            if stack is not None:
                y += len(stack)
        return x + .5, (max(self.sea_level, y) if ground <= self.sea_level else y) + 2., z + .5

    def find_dry_spawn(self, encoder, x=0, z=0, *, radius=64):
        """Find a supported dry position near a column, or return None."""
        if type(x) is not int or type(z) is not int:
            raise ValueError('spawn column coordinates must be integers')
        if type(radius) is not int or not 0 <= radius <= 128:
            raise ValueError('spawn search radius must be 0..128')
        self._validate(encoder)

        def candidate(bx, bz):
            ground = self.height_at(bx, bz)
            if ground <= self.sea_level or ground + 2 >= encoder.min_y + encoder.height:
                return None
            if self._carved(bx, ground, bz, ground) or self._carved(bx, ground - 1, bz, ground):
                return None
            if all(self.get_block(bx, y, bz, encoder) in self._plant_states for y in (ground + 1, ground + 2)):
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
                for dx, dz in (
                    (offset, distance),
                    (distance, -offset),
                    (-offset, -distance),
                    (-distance, offset),
                ):
                    point = candidate(x + dx, z + dz)
                    if point is not None:
                        return point
        return None

    def _validate(self, encoder):
        if not encoder.min_y + 16 <= self.sea_level <= encoder.min_y + encoder.height - 33:
            raise ValueError('landscape requires 16 blocks below and 32 above sea level')

    def _surface(self, x, z, h, kind):
        if kind == SWAMP:
            patch = self._hash(x // 4, z // 4, 12)
            if h < self.sea_level:
                return 'clay' if patch % 7 == 0 else 'mud'
            return 'mud' if patch & 3 == 0 else 'grass_block'
        if kind == BADLANDS:
            if h > self.sea_level + 8:
                return ('terracotta', 'orange_terracotta', 'yellow_terracotta', 'terracotta')[h & 3]
            return 'red_sand'
        if kind == MUSHROOM:
            return 'mycelium' if h > self.sea_level else 'dirt'
        if kind == COLD_OCEAN and h < self.sea_level - 1:
            return 'gravel'
        if kind == WARM_OCEAN and h < self.sea_level - 1:
            return 'sand'
        if h <= self.sea_level + 1:
            return 'gravel' if self._hash(x // 3, z // 3, 12) % 5 == 0 else 'sand'
        if kind == DESERT:
            return 'sand'
        if kind == ROCK:
            if h >= self.sea_level + 27:
                return 'snow_block'
            ore = self._hash(x // 2, z // 2, 37)
            return ('coal_ore' if ore & 1 else 'iron_ore') if ore % 11 == 0 else 'stone'
        if kind == SNOW:
            return 'snowy_grass_block'
        if kind == TAIGA and self._hash(x // 4, z // 4, 13) % 4 == 0:
            return 'podzol'
        return 'grass_block'

    def _soil(self, h, kind, y=None):
        if kind == ROCK:
            return 'stone'
        if kind == BADLANDS:
            if y is not None and (h - y) >= 3:
                return ('terracotta', 'orange_terracotta', 'yellow_terracotta', 'terracotta')[y & 3]
            return 'red_sand'
        if kind != SWAMP and (kind == DESERT or h <= self.sea_level + 1):
            return 'sand'
        return 'dirt'

    def _seabed(self, x, z, h, kind, reefs=None):
        if not self.surface_details or kind not in _SUBMERGED:
            return b''
        depth = self.sea_level - h
        if kind == WARM_OCEAN:
            density = (reefs[((z & 15) << 4) | (x & 15)] if reefs is not None
                       else self._noise(x, z, 8, 187))
            return self._beds.reef(self._hash, x, z, depth, density)
        return self._beds.column(self._hash, x, z, depth, cold=kind == COLD_OCEAN, river=kind == RIVER)

    def _shore_plant(self, x, z, h, kind, surface, nearby_height):
        sea = self.sea_level
        roll = self._hash(x, z, 14)
        if h < sea:
            if kind == SWAMP and roll % 6 == 0 and self._hash(x // 5, z // 5, 15) & 3:
                return 'lily_pad', sea + 1, 1
            return None
        if h == sea and surface in _CANE_SOILS and roll % 5 < 2 and self._hash(x // 5, z // 5, 15) & 3:
            if any(nearby_height(x + dx, z + dz) < sea for dx, dz in _CARDINAL):
                return 'sugar_cane', h + 1, 1 + (roll >> 10) % 3
        if kind == SWAMP:
            if roll % 13 == 0:
                return 'firefly_bush', h + 1, 1
            if roll % 7 == 0:
                return 'blue_orchid', h + 1, 1
            if roll % 5 == 0:
                return 'short_grass', h + 1, 1
        return None

    def _decor(self, x, z, h, kind):
        if h <= self.sea_level + 1 or kind in (ROCK, MUSHROOM):
            return None, 0
        roll = self._hash(x, z, 6)
        if kind == SNOW:
            return 'snow', 1
        if kind in (DESERT, BADLANDS):
            if roll % 113 == 0 and all(self.height_at(x + dx, z + dz) <= h for dx, dz in _CARDINAL):
                return 'cactus', 1 + (roll >> 16) % 3
            return ('dead_bush', 1) if roll % 29 == 0 else (None, 0)
        patch = self._hash(x // 7, z // 7, 23)
        if kind == SAVANNA and (patch & 3) != 0 and roll % 5 == 0:
            return ('tall_dry_grass' if (roll >> 8) % 3 == 0 else 'short_dry_grass'), 1
        if kind == CHERRY:
            if roll % 5 < 2:
                return 'pink_petals', 1
            if roll % 11 == 0:
                return 'short_grass', 1
            return None, 0
        if kind == MEADOW:
            if roll % 7 == 0:
                return 'wildflowers', 1
            if roll % 11 == 0:
                return _FLOWER_CHOICES[patch % len(_FLOWER_CHOICES)], 1
            if roll % 4 == 0:
                return 'short_grass', 1
            return None, 0
        if kind == FLOWER_FOREST:
            if roll % 4 == 0:
                return _FLOWER_CHOICES[((roll >> 4) + patch) % len(_FLOWER_CHOICES)], 1
            if roll % 6 == 0:
                return 'short_grass', 1
            return None, 0
        if kind == JUNGLE:
            if roll % 67 == 0:
                return 'melon', 1
            if roll % 19 == 0:
                return 'bamboo', 2 + ((roll >> 10) & 3)
            if roll % 3 == 0:
                return 'fern', 1
            return None, 0
        if roll % 17 == 0 and patch % 5 == 0:
            return ('poppy' if patch & 1 else 'dandelion'), 1
        if roll % 5 == 0:
            return ('fern' if kind in (TAIGA, DARK_FOREST) else 'short_grass'), 1
        return None, 0

    def _trees(self, x0, x1, z0, z1):
        for gz in range((z0 - _TREE_REACH) // 8, (z1 + _TREE_REACH) // 8 + 1):
            for gx in range((x0 - _TREE_REACH) // 8, (x1 + _TREE_REACH) // 8 + 1):
                noise = self._hash(gx, gz, 11)
                x, z = gx * 8 + 1 + (noise >> 8) % 6, gz * 8 + 1 + (noise >> 12) % 6
                if not x0 - _TREE_REACH <= x <= x1 + _TREE_REACH or not z0 - _TREE_REACH <= z <= z1 + _TREE_REACH:
                    continue
                h, kind = self._column(x, z)
                if kind == SWAMP:
                    if (
                        h >= self.sea_level
                        and noise % 4 == 0
                        and x0 - 3 <= x <= x1 + 3
                        and z0 - 3 <= z <= z1 + 3
                        and self._surface(x, z, h, kind) == 'grass_block'
                    ):
                        height = 5 + (noise >> 16) % 3
                        yield x, z, h, 'oak', _tree_layout('swamp_oak', height, 0), None
                    continue
                if h <= self.sea_level + 2 or h > self.sea_level + 22:
                    continue
                if kind not in (SAVANNA, CHERRY, JUNGLE, DARK_FOREST) and (
                    not x0 - 2 <= x <= x1 + 2 or not z0 - 2 <= z <= z1 + 2
                ):
                    continue
                if kind == PLAIN and noise % 5 == 0:
                    tree = 'oak'
                elif kind == MEADOW and noise % 9 == 0:
                    tree = 'birch' if (noise >> 5) & 1 else 'oak'
                elif kind == FOREST and noise % 3:
                    tree = 'birch' if (noise >> 5) % 7 == 0 else 'oak'
                elif kind == FLOWER_FOREST and noise % 3:
                    tree = 'birch' if (noise >> 5) % 3 == 0 else 'oak'
                elif kind == BIRCH and noise % 3:
                    tree = 'birch'
                elif kind == TAIGA and noise % 3:
                    tree = 'spruce'
                elif kind == SNOW and noise % 6 == 0:
                    tree = 'spruce'
                elif kind == SAVANNA and noise % 5 == 0:
                    tree = 'acacia'
                elif kind == CHERRY and noise % 3:
                    tree = 'cherry'
                elif kind == JUNGLE and noise % 2 == 0:
                    tree = 'jungle'
                elif kind == DARK_FOREST and noise % 2 == 0:
                    tree = 'dark_oak'
                else:
                    continue
                if self._carved(x, h, z, h):
                    continue
                direction = (noise >> 20) & 3 if tree in ('acacia', 'cherry') else 0
                if tree == 'spruce':
                    trunk = 6 + (noise >> 16) % 3
                elif tree == 'jungle':
                    trunk = 7 + (noise >> 16) % 4
                elif tree in ('birch', 'acacia', 'cherry'):
                    trunk = 5 + (noise >> 16) % 2
                else:
                    trunk = 4 + (noise >> 16) % 2
                layout = _tree_layout(tree, trunk, direction)

                nest = None
                if tree in ('oak', 'birch', 'cherry'):
                    mod = 3 if kind in (FLOWER_FOREST, MEADOW, CHERRY) else 10
                    if (noise >> 2) % mod == 0:
                        ndir_dx, ndir_dz, ncode = _BEE_NEST_DIRS[(noise >> 24) & 3]
                        crown_bottom_dy = layout[1][0][0] - 1
                        # A cherry crown can lean one block away from the
                        # trunk. Hang the nest from the log at this height.
                        log_dx, log_dz = layout[0][crown_bottom_dy - 1]
                        nx, nz = x + log_dx + ndir_dx, z + log_dz + ndir_dz
                        ny = h + crown_bottom_dy
                        if ny > self.height_at(nx, nz):
                            nest = (nx, ny, nz, ncode)
                yield x, z, h, tree, layout, nest

    def bee_nests_in_chunk(self, cx: int, cz: int) -> list[tuple[int, int, int]]:
        """Return world `(x, y, z)` coordinates of all natural bee nests inside `(cx, cz)`."""
        x0, z0 = cx * 16, cz * 16
        x1, z1 = x0 + 15, z0 + 15
        out: list[tuple[int, int, int]] = []
        for *_, nest in self._trees(x0 - 1, x1 + 1, z0 - 1, z1 + 1):
            if nest is not None and x0 <= nest[0] <= x1 and z0 <= nest[2] <= z1:
                out.append((nest[0], nest[1], nest[2]))
        return out

    def _surface_detail(self, cell_x, cell_z):
        key = cell_x, cell_z, bool(self.caves)
        if self._detail_cell != key:
            self._detail = surface_details.plan(self, cell_x, cell_z, _BIOMES)
            self._detail_cell = key
        return self._detail

    def _detail_stack(self, x, z, ground):
        detail = self._surface_detail(x >> 5, z >> 5)
        return detail.stack(self, x, z, ground) if detail is not None else None

    def get_block(self, x, y, z, encoder):
        self._validate(encoder)
        m = self.materials
        if y == encoder.min_y:
            return m['bedrock']
        if self.structures and y > encoder.min_y:
            st = structures.block_at(self, x, y, z)
            if st is not None:
                return st
        h, kind = self._column(x, z)
        if y <= h:
            if self.caves and y < h and y > cave_shapes.lava_level(self.sea_level, encoder.min_y):
                spans = cave_shapes.nearby_spans(self, x, y, z, encoder.min_y, h)
                cx, cz = x >> 4, z >> 4
                if spans or self._hash(cx, cz, 941) % 14 == 0 or self._hash(cx >> 2, cz >> 2, 971) % 6 == 0:
                    column = _CaveColumn(self, x, z, encoder, h, kind)
                    target = x & 15, z & 15
                    runs = {(target[1] << 4) | target[0]: spans} if spans else {}
                    cave_shapes.decorate_chunk(self, column, cx, cz, column, runs, target=target)
                    return column.get_block(target[0], y, target[1])
            return self._ground_block(x, y, z, encoder, h, kind)
        if y <= self.sea_level:
            if y < self.sea_level:
                stack = self._seabed(x, z, h, kind)
                if y - h <= len(stack):
                    return self._palette[stack[y - h - 1]]
            return m['water']
        result = 0
        above = y - h - 1
        if self.surface_details and above < _DETAIL_HEIGHT and h > self.sea_level:
            stack = self._detail_stack(x, z, h)
            if stack is not None and above < len(stack):
                result = self._palette[stack[above]]
        if not result and (h == self.sea_level or kind == SWAMP):
            surface = self._surface(x, z, h, kind)
            plant = self._shore_plant(x, z, h, kind, surface, self.height_at)
            if plant is not None:
                name, start, count = plant
                if start <= y < start + count:
                    result = m[name]
        elif not result:
            decor, height = self._decor(x, z, h, kind)
            if decor and y <= h + height and not self._carved(x, h, z, h):
                result = m[decor]
        for tx, tz, base, tree, (trunk, crown), nest in self._trees(x - 1, x + 1, z - 1, z + 1):
            if nest is not None and (x, y, z) == nest[:3]:
                return m[nest[3]]
            dx, dz = x - tx, z - tz
            dy = y - base
            if 1 <= dy <= len(trunk) and (dx, dz) == trunk[dy - 1]:
                return m[tree + '_log']
            if result in self._plant_states:
                for layer, cx, cz, radius in crown:
                    if dy == layer and _inside_crown(dx - cx, dz - cz, radius):
                        result = m[tree + '_leaves']
                        break
        return result

    def _ground_block(self, x, y, z, encoder, h, kind):
        m = self.materials
        if y <= encoder.min_y + 4 and self._hash(x, z, 271 + y) % 5 < encoder.min_y + 5 - y:
            return m['bedrock']
        if self._carved(x, y, z, h):
            return m['lava'] if y <= cave_shapes.lava_level(self.sea_level, encoder.min_y) else 0
        if y == h:
            state = m[self._surface(x, z, h, kind)]
        elif y >= h - 3:
            state = m[self._soil(h, kind, y)]
        elif kind == BADLANDS and y >= h - 10:
            state = m[('terracotta', 'orange_terracotta', 'yellow_terracotta', 'terracotta')[y & 3]]
        elif kind == DESERT and y == h - 4:
            state = m['sandstone']
        else:
            state = m['stone']
        if state != m['stone']:
            return state
        state = geology.state_at(self, x, y, z, encoder)
        if self.caves and state in (m['stone'], self.geology['deepslate']):
            self._region(x, z)
            for px, py, pz, rock in self._deposits:
                if abs(y - py) <= 1 and abs(y - py) <= cave_shapes.seam_half_height(x % 64 - px, z % 64 - pz):
                    return rock
        return state

    def _carve(self, deep, low, cx, cz, bottom, heights, kinds, column):
        x0, z0 = cx * 16, cz * 16
        sea = self.sea_level
        lava_y = cave_shapes.lava_level(sea, low)
        air_code = self._codes['air']
        lava_code = self._codes['lava']
        carved_spans: dict[int, list[tuple[int, int]]] = {}
        max_h = max(heights)

        def apply_span(lx, lz, start, end):
            i = (lz << 4) + lx
            h = heights[i]
            start = max(low + 1, start)
            end = min(end, h if h > sea + 2 else h - 4)
            if start > end:
                return
            carved_spans.setdefault(i, []).append((start, end))
            if end == h:
                _, plant_height = self._decor(x0 + lx, z0 + lz, h, kinds[i])
                if plant_height:
                    column(i, h + 1, h + plant_height, air_code)
            if end >= bottom:
                s_hi = max(bottom, start)
                if s_hi <= lava_y:
                    lava_end = min(end, lava_y)
                    column(i, s_hi, lava_end, lava_code)
                    if lava_end < end:
                        column(i, lava_end + 1, end, air_code)
                else:
                    column(i, s_hi, end, air_code)
            while start < bottom and start <= end:
                si, ly = divmod(start - low, 16)
                count = min(16 - ly, end - start + 1)
                section = deep.get(si)
                if section is None:
                    section = deep[si] = bytearray(4096)
                at = (ly * 16 + lz) * 16 + lx
                if start <= lava_y:
                    lcnt = min(count, lava_y - start + 1)
                    section[at:at + 256 * lcnt:256] = b'\3' * lcnt
                    if lcnt < count:
                        at2 = at + 256 * lcnt
                        acnt = count - lcnt
                        section[at2:at2 + 256 * acnt:256] = b'\2' * acnt
                else:
                    section[at:at + 256 * count:256] = b'\2' * count
                start += count

        for lx, lz, start, end in cave_shapes.noise_carve_spans(self._seed, sea, x0, z0, low, max_h):
            apply_span(lx, lz, start, end)

        for passage in self._region(x0, z0):
            for lx, lz, start, end in passage.columns(x0 % 64, z0 % 64):
                apply_span(lx, lz, start, end)

        return carved_spans

    def _heights(self, cx, cz, *, with_kinds=False):
        continental = self._grid(cx, cz, 512, 101)
        coarse = self._grid(cx, cz, 64, 1)
        detail = self._grid(cx, cz, 16, 2)
        rivers = self._grid(cx, cz, 128, 104)
        heights = [self._height(continental[i], coarse[i], detail[i], rivers[i]) for i in range(256)]
        if not with_kinds:
            return heights
        heat = self._grid(cx, cz, 256, 105)
        moisture = self._grid(cx, cz, 256, 106)
        kinds = [self._kind(heights[i], heat[i], moisture[i], rivers[i], continental[i]) for i in range(256)]
        return heights, kinds

    def generate(self, cx, cz, encoder):
        self._validate(encoder)
        low, high = encoder.min_y, encoder.min_y + encoder.height - 1
        m = self.materials
        codes = self._codes
        x0, z0 = cx * 16, cz * 16
        heights, kinds = self._heights(cx, cz, with_kinds=True)
        chunk = ChunkBlocks(low, encoder.height)
        floor = max(0, (min(heights) - 11 - low) // 16)
        bottom = low + floor * 16
        raw = [None] * (encoder.height // 16)
        runs, plant_codes = self._runs, self._plant_codes
        deep = {}

        def column(index, start, end, code):
            start = max(start, bottom)
            end = min(end, high)
            run = runs[code]
            while start <= end:
                si, ly = divmod(start - low, 16)
                count = min(16 - ly, end - start + 1)
                section = raw[si]
                if section is None:
                    section = raw[si] = bytearray(4096)
                at = (ly << 8) + index
                section[at:at + (count << 8):256] = run[:count]
                start += count

        def put(index, y, code, air=False):
            if not bottom <= y <= high:
                return
            si, ly = divmod(y - low, 16)
            section = raw[si]
            if section is None:
                section = raw[si] = bytearray(4096)
            at = (ly << 8) + index
            if not air or section[at] in plant_codes:
                section[at] = code

        def nearby_height(wx, wz):
            lx, lz = wx - x0, wz - z0
            return heights[lz * 16 + lx] if 0 <= lx < 16 and 0 <= lz < 16 else self.height_at(wx, wz)

        sea = self.sea_level
        stone, water = codes['stone'], codes['water']
        terracotta_band = (
            codes['terracotta'],
            codes['orange_terracotta'],
            codes['yellow_terracotta'],
            codes['terracotta'],
        )
        reefs = self._grid(cx, cz, 8, 187) if self.surface_details and WARM_OCEAN in kinds else None
        for i, (h, kind) in enumerate(zip(heights, kinds)):
            wx, wz = x0 + (i & 15), z0 + (i >> 4)
            surface = self._surface(wx, wz, h, kind)
            soil = self._soil(h, kind)
            if kind == BADLANDS:
                column(i, bottom, h - 11, stone)
                for wy in range(max(bottom, h - 10), h - 2):
                    put(i, wy, terracotta_band[wy & 3])
                column(i, max(bottom, h - 2), h - 1, codes['red_sand'])
            else:
                column(i, bottom, h - 4, stone)
                column(i, h - 3, h - 1, codes[soil])
                if kind == DESERT:
                    put(i, h - 4, codes['sandstone'])
            put(i, h, codes[surface])
            if h < sea:
                column(i, h + 1, sea, water)
                stack = self._seabed(wx, wz, h, kind, reefs)
                if stack:
                    for wy, code in enumerate(stack, h + 1):
                        put(i, wy, code)
            if h == sea or kind == SWAMP:
                plant = self._shore_plant(wx, wz, h, kind, surface, nearby_height)
                if plant is not None:
                    name, start, count = plant
                    column(i, start, start + count - 1, codes[name])
            else:
                decor, height = self._decor(wx, wz, h, kind)
                if decor:
                    column(i, h + 1, h + height, codes[decor])

        carved_spans = {}
        if self.caves:
            carved_spans = self._carve(deep, low, cx, cz, bottom, heights, kinds, column)
        if self.surface_details:
            detail_obj = self._surface_detail(cx >> 1, cz >> 1)
            if detail_obj is not None:
                for dx, dz in detail_obj.columns:
                    wx, wz = detail_obj.x + dx, detail_obj.z + dz
                    x, z = wx - x0, wz - z0
                    if 0 <= x < 16 and 0 <= z < 16:
                        ground = heights[z * 16 + x]
                        stack = detail_obj.stack(self, wx, wz, ground)
                        if stack is not None:
                            for y, code in enumerate(stack, ground + 1):
                                put(z * 16 + x, y, code)

        for tx, tz, base, tree, (trunk, crown), nest in self._trees(x0 - 1, x0 + 16, z0 - 1, z0 + 16):
            x, z = tx - x0, tz - z0
            leaves, log = codes[tree + '_leaves'], codes[tree + '_log']
            for dy, ox, oz, radius in crown:
                y = base + dy
                for dx, dz in _crown_offsets(radius):
                    lx, lz = x + ox + dx, z + oz + dz
                    if 0 <= lx < 16 and 0 <= lz < 16 and y > heights[lz * 16 + lx]:
                        put(lz * 16 + lx, y, leaves, True)
            for dy, (dx, dz) in enumerate(trunk, 1):
                lx, lz, y = x + dx, z + dz, base + dy
                if 0 <= lx < 16 and 0 <= lz < 16 and y > heights[lz * 16 + lx]:
                    put(lz * 16 + lx, y, log)
            if nest is not None:
                nlx, ny, nlz, ncode = nest[0] - x0, nest[1], nest[2] - z0, nest[3]
                if 0 <= nlx < 16 and 0 <= nlz < 16 and ny > heights[nlz * 16 + nlx]:
                    put(nlz * 16 + nlx, ny, codes[ncode])

        if floor:
            if 0 not in deep:
                deep[0] = bytearray(4096)
            base, bedrock_code = deep[0], 1
        else:
            if raw[0] is None:
                raw[0] = bytearray(4096)
            base, bedrock_code = raw[0], codes['bedrock']
        geology.blend_rock(self, cx, cz, low, deep, base, bedrock_code)
        deepslate = self.geology['deepslate']
        for si in range(floor):
            y = low + 16 * si
            rock = deepslate if y < self.rock_boundary else m['stone']
            section = deep.get(si)
            if section is None:
                chunk.fill_section(si, rock)
            else:
                palette = (rock, m['bedrock'], 0, m['lava'])
                if y == self.rock_boundary:
                    palette += (deepslate,)
                chunk.set_section(si, palette, section, fluid_states=(m['lava'],))
        fluid_states = self._fluid_states
        for si, section in enumerate(raw):
            if section is not None:
                chunk.set_section(si, self._palette, section, fluid_states=fluid_states)

        geology.decorate(self, chunk, cx, cz, biome_hint=_BIOMES[kinds[136]])
        if self.caves:
            self._region(x0, z0)
            hosts = (m['stone'], self.geology['deepslate'])
            for px, py, pz, rock in self._deposits:
                lx, lz = px - x0 % 64, pz - z0 % 64
                for x in range(max(0, lx - 4), min(15, lx + 4) + 1):
                    for z in range(max(0, lz - 4), min(15, lz + 4) + 1):
                        half = cave_shapes.seam_half_height(x - lx, z - lz)
                        for y in range(max(low + 1, py - half), min(high, py + half) + 1):
                            if chunk.get_block(x, y, z) in hosts:
                                chunk.set_block(x, y, z, rock)
            cave_shapes.decorate_chunk(self, chunk, cx, cz, heights, carved_spans)
        if self.structures:
            structures.decorate_chunk(self, chunk, cx, cz)

        biome_cells = []
        for z in (2, 6, 10, 14):
            for x in (2, 6, 10, 14):
                biome_cells.append(encoder.biome_ids['minecraft:' + _BIOMES[kinds[z * 16 + x]]])
        chunk.set_biomes(BiomeSection(biome_cells * 4))
        return chunk
