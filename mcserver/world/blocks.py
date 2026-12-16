"""Sparse chunks and paletted, bit-packed sections; no per-block Python objects.

State IDs are 26.1 IDs. Fluid presence is explicit (including waterlogged states).
This module knows no physics, networking, persistence or tasks.
"""
from array import array
import sys

MAX_STATE = 29872  # minecraft-data data/pc/26.1/blocks.json
AIR_STATES = frozenset((0, 15292, 15293))
_EXPAND_TABLES = {}  # at most three pairs of 256-byte translation tables


def _expansion_tables(bits):
    tables = _EXPAND_TABLES.get(bits)
    if tables is None:
        low, high = bytearray(256), bytearray(256)
        mask = (1 << bits) - 1
        for value in range(256):
            expanded = sum(((value >> shift) & mask) << (shift*2)
                           for shift in range(0, 8, bits))
            low[value], high[value] = expanded & 255, expanded >> 8
        tables = _EXPAND_TABLES[bits] = bytes(low), bytes(high)
    return tables


def validate_state(state, fluid=False):
    if type(state) is not int or not 0 <= state <= MAX_STATE:
        raise ValueError("state must be a Minecraft 26.1 block state ID")
    if type(fluid) is not bool or (fluid and state in AIR_STATES):
        raise ValueError("fluid must be bool and air cannot contain fluid")


class BlockSection:
    __slots__ = ("palette", "counts", "bits", "data")

    def __init__(self, state=0, *, fluid=False):
        validate_state(state, fluid)
        self.palette = array('I', [(state << 1) | fluid])
        self.counts = array('H', [4096])
        self.bits = 0
        self.data = bytearray()

    @classmethod
    def from_palette(cls, palette, indices, fluid_states=()):
        """Build once from 4096 byte indices; temporary per-block objects are avoided."""
        if not isinstance(indices, (bytes, bytearray)) or len(indices) != 4096 or not 1 <= len(palette) <= 256:
            raise ValueError("4096 byte indices and a 1..256 state palette required")
        # Decorated terrain uses a shared catalogue with many unused indices.
        # Count only present entries, retaining the original palette order.
        present = sorted(set(indices)) if len(palette) > 16 else None
        last_index = present[-1] if present is not None else max(indices)
        if last_index >= len(palette) or len(set(palette)) != len(palette):
            raise ValueError("invalid/duplicate palette entry")
        candidates = present if present is not None else range(last_index + 1)
        used = [(i, count) for i in candidates if (count := indices.count(i))]
        section = cls()
        section.palette = array('I', ((palette[i] << 1) | (palette[i] in fluid_states) for i, _ in used))
        for value in section.palette:
            validate_state(value >> 1, bool(value & 1))
        section.counts = array('H', (n for _, n in used))
        if len(used) == 1:
            return section
        required = (len(used)-1).bit_length()
        section.bits = next(b for b in (1,2,4,8) if b >= required)
        translate = bytearray(256)
        for new, (old, _) in enumerate(used):
            translate[old] = new
        values = indices.translate(bytes(translate))
        per_byte = 8 // section.bits
        if per_byte == 1:
            section.data = bytearray(values)
        else:
            # Each slice contributes one field to every output byte. Indices
            # fit in section.bits, so shifting a lane cannot cross a byte.
            packed = 0
            for lane in range(per_byte):
                packed |= int.from_bytes(values[lane::per_byte], 'little') << (lane * section.bits)
            section.data = bytearray(packed.to_bytes(4096 // per_byte, 'little'))
        return section

    @staticmethod
    def _unpack(data, bits, index):
        if bits == 0:
            return 0
        if bits == 16:
            return data[index*2] | data[index*2+1] << 8
        bit = index * bits
        return (data[bit // 8] >> (bit % 8)) & ((1 << bits) - 1)

    def _index(self, index):
        return self._unpack(self.data, self.bits, index)

    def _put(self, index, value):
        if self.bits == 16:
            self.data[index*2] = value & 255
            self.data[index*2+1] = value >> 8
        else:
            bit = index * self.bits
            mask = ((1 << self.bits) - 1) << (bit % 8)
            self.data[bit // 8] = (self.data[bit // 8] & ~mask) | (value << (bit % 8))

    def _resize(self, bits):
        old_data, old_bits = self.data, self.bits
        self.data = bytearray(4096 * bits // 8)
        self.bits = bits
        # A uniform section has palette index zero everywhere. bytearray is
        # already zeroed; unpacking/repacking 4096 zeroes adds no information.
        if not old_bits:
            return
        if bits == old_bits*2:
            if old_bits == 8:
                self.data[::2] = old_data
            else:
                low, high = _expansion_tables(old_bits)
                self.data[::2] = old_data.translate(low)
                self.data[1::2] = old_data.translate(high)
            return
        for i in range(4096):
            self._put(i, self._unpack(old_data, old_bits, i))

    def value(self, index):
        return self.palette[self._index(index)]

    def set(self, index, state, fluid=False):
        value = (state << 1) | fluid
        old = self._index(index)
        if self.palette[old] == value:
            return False
        try:
            slot = self.palette.index(value)
        except ValueError:
            # Reuse dead palette slots; repeated edits cannot grow the palette.
            slot = next((i for i, count in enumerate(self.counts) if not count), len(self.palette))
            if self.counts[old] == 1:
                slot = old
            if slot == len(self.palette):
                required = slot.bit_length()
                bits = next(b for b in (1, 2, 4, 8, 16) if b >= required)
                if bits != self.bits:
                    self._resize(bits)
                self.palette.append(value)
                self.counts.append(0)
            else:
                self.palette[slot] = value
        self.counts[old] -= 1
        self.counts[slot] += 1
        if self.counts[slot] == 4096:
            self.palette = array('I', [value])
            self.counts = array('H', [4096])
            self.bits = 0
            self.data = bytearray()
        else:
            self._put(index, slot)
        return True

    @property
    def nonair(self):
        return sum(n for v, n in zip(self.palette, self.counts) if v >> 1 not in AIR_STATES)

    @property
    def fluids(self):
        return sum(n for v, n in zip(self.palette, self.counts) if v & 1)


class ChunkBlocks:
    """Local x/z, world y. Missing sections are air. Generators return fresh chunks."""
    __slots__ = ("min_y", "height", "_sections", "_biomes", "_unknown_fluids", "biomes")

    def __init__(self, min_y=-64, height=384):
        if type(min_y) is not int or type(height) is not int or min_y % 16 or height <= 0 or height % 16:
            raise ValueError("dimension must use positive, section-aligned height/min_y")
        self.min_y, self.height = min_y, height
        self._sections = {}
        self._biomes = {}
        self.biomes = None
        self._unknown_fluids = {}

    @property
    def byte_size(self):
        """Conservative retained-object charge for the bounded snapshot cache."""
        from .biomes import BiomeSection
        size = sys.getsizeof(self)
        if self.biomes is not None:size+=self.biomes.byte_size
        for mapping in (self._sections, self._biomes, self._unknown_fluids):
            size += sys.getsizeof(mapping)
            for key, value in mapping.items():
                size += sys.getsizeof(key) + sys.getsizeof(value)
                if isinstance(value, BlockSection):
                    size += sum(sys.getsizeof(a) for a in (value.palette, value.counts, value.data))
                elif isinstance(value,BiomeSection):size+=value.byte_size-sys.getsizeof(value)
        return size

    def set_biomes(self,values,section=None):
        """Set a scalar or64 quart cells. None section supplies the whole column."""
        from .biomes import BiomeSection
        value=values if isinstance(values,BiomeSection) else BiomeSection(values)
        if section is None:self.biomes=value;self._biomes.clear()
        elif type(section) is int and 0<=section<self.height//16:self._biomes[section]=value
        else:raise ValueError('biome section outside dimension')

    def get_biome(self,x,y,z,default=None):
        """Read a quart cell; default supplies an implicit encoder biome."""
        si,index=self._position(x,y,z);value=self._biomes.get(si,self.biomes)
        if value is None:return default
        from .biomes import BiomeSection
        if isinstance(value,bytes):value=BiomeSection.decode(value)
        return value.value(((y-self.min_y)%16//4*4+z//4)*4+x//4)

    def set_biome(self,x,y,z,biome,*,default=None):
        si,index=self._position(x,y,z)
        from .biomes import BiomeSection
        value=self._biomes.get(si,self.biomes)
        if value is None:
            if default is None:raise ValueError('supply encoder default for an implicit biome section')
            value=BiomeSection(default)
        if isinstance(value,bytes):value=BiomeSection.decode(value)
        changed=value.with_value(((y-self.min_y)%16//4*4+z//4)*4+x//4,biome)
        if changed is value:return False
        self._biomes[si]=changed;return True

    def _position(self, x, y, z):
        if type(x) is not int or type(y) is not int or type(z) is not int or not (
            0 <= x < 16 and 0 <= z < 16 and self.min_y <= y < self.min_y + self.height
        ):
            raise ValueError("block is outside chunk/dimension bounds")
        si, ly = divmod(y - self.min_y, 16)
        return si, (ly << 8) + (z << 4) + x

    def get_block(self, x, y, z):
        si, index = self._position(x, y, z)
        section = self._sections.get(si)
        return section.value(index) >> 1 if section else 0

    def get_height(self,x,z):
        """WORLD_SURFACE: first Y above the highest non-air state in a column."""
        self._position(x,self.min_y,z)
        for si in sorted(self._sections,reverse=True):
            section=self._sections[si]
            if not section.nonair:continue
            if not section.bits:return self.min_y+si*16+16
            for ly in range(15,-1,-1):
                if section.value((ly*16+z)*16+x)>>1 not in AIR_STATES:
                    return self.min_y+si*16+ly+1
        return self.min_y

    def set_block(self, x, y, z, state, *, fluid=False):
        si, index = self._position(x, y, z)
        validate_state(state, fluid)
        section = self._sections.get(si)
        if section and section.value(index) == ((state << 1) | fluid):
            return False
        if si in self._unknown_fluids:
            raise ValueError("legacy fluid section lacks per-block fluid data; return ChunkBlocks from the generator")
        if section is None:
            if state == 0:
                return False
            section = BlockSection()
        section.set(index, state, fluid)
        if not section.bits and section.palette[0] == 0:
            self._sections.pop(si, None)
        else:
            self._sections[si] = section
        return True

    def set_section(self, section_index, palette, indices, *, fluid_states=()):
        """Bulk generator API: 4096 byte indices in (y*16+z)*16+x order."""
        if type(section_index) is not int or not 0 <= section_index < self.height//16:
            raise ValueError("section index is outside dimension bounds")
        section = BlockSection.from_palette(palette, indices, fluid_states)
        self._unknown_fluids.pop(section_index, None)
        if not section.bits and section.palette[0] == 0:
            self._sections.pop(section_index, None)
        else:
            self._sections[section_index] = section

    def fill_section(self, section_index, state, *, fluid=False):
        if type(section_index) is not int or not 0 <= section_index < self.height//16:
            raise ValueError("section index is outside dimension bounds")
        validate_state(state, fluid)
        self._unknown_fluids.pop(section_index, None)
        if state == 0:
            self._sections.pop(section_index, None)
        else:
            self._sections[section_index] = BlockSection(state, fluid=fluid)
