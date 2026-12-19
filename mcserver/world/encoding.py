"""Minecraft 26.1 section encoder; empty sections and light buffers are shared."""
from array import array
import struct
import sys

from ..protocol.buffer import PacketReader, PacketWriter, ProtocolError


def _read_palette(reader, size, min_indirect, max_indirect, direct_bits):
    bits = reader.read_ubyte()
    if not bits:
        return [reader.read_varint()], reader.pos, 0
    if not (min_indirect <= bits <= max_indirect or bits == direct_bits):
        raise ProtocolError("unsupported palette width")
    palette = None
    if bits <= max_indirect:
        count = reader.read_varint()
        if not 1 <= count <= (1 << bits):
            raise ProtocolError("invalid palette length")
        palette = [reader.read_varint() for _ in range(count)]
    offset = reader.pos
    per_word = 64 // bits
    length = ((size + per_word - 1) // per_word) * 8
    if length > reader.remaining():
        raise ProtocolError("truncated palette indices")
    reader.pos += length
    return palette, offset, bits


def _section_counts(reader):
    nonair, fluids = reader.read_short(), reader.read_short()
    if not 0 <= nonair <= 4096 or not 0 <= fluids <= 4096:
        raise ProtocolError("invalid section counts")
    return nonair, fluids


def _section_values(data, offset, bits):
    per_word = 64 // bits
    mask = (1 << bits) - 1
    for start in range(0, 4096, per_word):
        word = struct.unpack_from('>Q', data, offset)[0]
        offset += 8
        for index in range(start, min(4096, start + per_word)):
            yield index, word & mask
            word >>= bits


class PackedSnapshot:
    """Read a worker's immutable sections without unpacking 4096 cells per section.

    Only used for built-in generators. On the first edit we need the native
    generator's fluid flags, which the wire's aggregate counts cannot restore.
    """
    __slots__ = ('data', 'min_y', '_rows', '_values', 'byte_size')

    def __init__(self, data, encoder):
        self.data = data
        self.min_y = encoder.min_y
        reader = PacketReader(data)
        rows = self._rows = array('I')
        values = self._values = array('H')
        for _ in range(encoder.section_count):
            _section_counts(reader)
            for palette, offset, bits in (_read_palette(reader, 4096, 4, 8, 15),
                                          _read_palette(reader, 64, 1, 3, encoder.biome_bits)):
                rows.extend((offset, bits, len(values), len(palette) if palette else 0))
                if palette:
                    values.extend(palette)
        if reader.remaining():
            raise ProtocolError('trailing chunk section bytes')
        # Instance._remember_snapshot already charges for the shared data.
        self.byte_size = sys.getsizeof(self) + sys.getsizeof(rows) + sys.getsizeof(values)

    def _value(self, row, index):
        rows = self._rows
        i = row * 4
        bits = rows[i + 1]
        if not bits:
            return self._values[rows[i + 2]]
        word, slot = divmod(index, 64 // bits)
        packed = struct.unpack_from('>Q', self.data, rows[i] + 8 * word)[0]
        value = (packed >> (slot * bits)) & ((1 << bits) - 1)
        count = rows[i + 3]
        if not count:
            return value
        if value >= count:
            raise ProtocolError('palette index out of bounds')
        return self._values[rows[i + 2] + value]

    def get_block(self, x, y, z):
        si, ly = divmod(y - self.min_y, 16)
        return self._value(si * 2, (ly << 8) | (z << 4) | x)

    def column_height(self, x, z, flags, kind):
        """Read one height from packed data when the lighting cache has expired."""
        col = (z << 4) | x
        for si in range(len(self._rows) // 8 - 1, -1, -1):
            row = si * 2
            if not self._rows[si * 8 + 1]:
                if flags[self._value(row, 0)] & kind:
                    return self.min_y + (si + 1) * 16
                continue
            for ly in range(15, -1, -1):
                if flags[self._value(row, (ly << 8) | col)] & kind:
                    return self.min_y + si * 16 + ly + 1
        return self.min_y

    def get_biome(self, x, y, z, default):
        si, ly = divmod(y - self.min_y, 16)
        return self._value(si * 2 + 1, ((ly >> 2) << 4) | ((z >> 2) << 2) | (x >> 2))


class ChunkEncoder:
    __slots__ = ("dimension", "dimension_type_id", "coordinate_scale", "_biome_name", "biome_id", "biome_ids", "biome_bits", "world_clock_id", "min_y", "height",
                 "section_count", "empty_section", "empty_data", "light_data", "has_skylight")

    def __init__(self, registries, dimension="minecraft:overworld", biome="minecraft:plains") -> None:
        dim = registries.entry("minecraft:dimension_type", dimension)["value"]
        self.dimension = dimension
        self.dimension_type_id = registries.index_of("minecraft:dimension_type", dimension)
        self.coordinate_scale = dim["coordinate_scale"]["value"]
        self._biome_name = biome
        self.biome_id = registries.index_of("minecraft:worldgen/biome", biome)
        self.biome_ids=registries.indices('minecraft:worldgen/biome')
        self.biome_bits=max(1,(len(self.biome_ids)-1).bit_length())
        clock=dim.get('default_clock')
        self.world_clock_id = registries.index_of('minecraft:world_clock',clock['value']) if clock else None
        self.min_y, self.height = dim["min_y"]["value"], dim["height"]["value"]
        self.has_skylight = bool(dim['has_skylight']['value'])
        self.section_count = self.height // 16
        w = PacketWriter().write_short(0).write_short(0)  # block count, fluid count (26.1)
        w.write_ubyte(0).write_varint(0)  # air; no data-array length in 1.21.5+
        self._write_biomes(w)
        self.empty_section = w.getvalue()
        self.empty_data = self.empty_section * self.section_count
        self.light_data = self._build_light()

    def to_spec(self) -> tuple:
        """Return an immutable primitive spec shareable across subinterpreters."""
        return (
            self.dimension,
            self.dimension_type_id,
            self.coordinate_scale,
            self._biome_name,
            self.biome_id,
            tuple(self.biome_ids.items()),
            self.world_clock_id,
            self.min_y,
            self.height,
            self.has_skylight,
        )

    @classmethod
    def from_spec(cls, spec: tuple) -> "ChunkEncoder":
        """Reconstruct a ChunkEncoder from ``to_spec()`` without reading JSON registries."""
        (
            dimension,
            dim_type_id,
            coord_scale,
            biome_name,
            biome_id,
            biome_items,
            world_clock_id,
            min_y,
            height,
            has_skylight,
        ) = spec
        obj = cls.__new__(cls)
        obj.dimension = dimension
        obj.dimension_type_id = dim_type_id
        obj.coordinate_scale = coord_scale
        obj._biome_name = biome_name
        obj.biome_id = biome_id
        obj.biome_ids = dict(biome_items)
        obj.biome_bits = max(1, (len(obj.biome_ids) - 1).bit_length())
        obj.world_clock_id = world_clock_id
        obj.min_y = min_y
        obj.height = height
        obj.has_skylight = has_skylight
        obj.section_count = height // 16
        w = PacketWriter().write_short(0).write_short(0)
        w.write_ubyte(0).write_varint(0)
        obj._write_biomes(w)
        obj.empty_section = w.getvalue()
        obj.empty_data = obj.empty_section * obj.section_count
        obj.light_data = obj._build_light()
        return obj

    def _write_biomes(self, w, biome=None, encoded=None):
        if biome is None:
            w.write_ubyte(0).write_varint(self.biome_id)
            return
        if not isinstance(biome, bytes):
            payload = encoded.get(biome)
            if payload is None:
                payload = encoded[biome] = biome.encode(len(self.biome_ids))
            biome = payload
        w.write_bytes(biome)

    def encode_biomes(self, chunk):
        """Serialize only biome palettes, in the same bottom-up order as a chunk."""
        if (chunk.min_y, chunk.height) != (self.min_y, self.height):
            raise ValueError("chunk dimension does not match encoder")
        writer, shared = PacketWriter(), {}
        for si in range(self.section_count):
            self._write_biomes(writer, chunk._biomes.get(si, chunk.biomes), shared)
        return writer.getvalue()

    @staticmethod
    def _write_compact_section(w,section):
        """Reuse fresh storage palette indices; no4096 state/dict roundtrips."""
        if len(section.palette)>256 or any(not count for count in section.counts):return False
        states=tuple(value>>1 for value in section.palette)
        if len(set(states))!=len(states):return False  # explicit wet/dry aliases
        bits=max(4,(len(states)-1).bit_length());w.write_ubyte(bits).write_varint(len(states))
        for state in states:w.write_varint(state)
        raw=section.data;stored=section.bits
        if stored<4:
            from .blocks import _expansion_tables
            while stored<4:
                low,high=_expansion_tables(stored);expanded=bytearray(len(raw)*2)
                expanded[::2]=raw.translate(low);expanded[1::2]=raw.translate(high)
                raw=expanded;stored*=2
        if stored==bits:
            words=array('Q');words.frombytes(raw)
            if sys.byteorder=='little':words.byteswap()
            w.write_bytes(words.tobytes());return True
        # Fresh17..128-entry sections use byte storage but5..7 network bits.
        # Other layouts are excluded by the fresh-palette guards above.
        per_long=64//bits
        for start in range(0,4096,per_long):
            word=0
            for j in range(min(per_long,4096-start)):
                value=raw[start+j] if stored==8 else section._index(start+j)
                word|=value<<(j*bits)
            w.write_ulong(word)
        return True

    def encode_blocks(self, blocks, fluid_counts=None):
        """Compatibility helper. Prefer ChunkBlocks with explicit per-block fluids."""
        from .blocks import ChunkBlocks
        chunk = ChunkBlocks(self.min_y, self.height)
        for x, y, z, state in blocks:
            chunk.set_block(x, y, z, state)
        for si, count in (fluid_counts or {}).items():
            if type(si) is not int or not 0 <= si < self.section_count or not 0 <= count <= 4096:
                raise ValueError("invalid fluid section/count")
            if count:
                chunk._unknown_fluids[si] = count
        return self.encode_chunk(chunk)

    def encode_chunk(self, chunk):
        if (chunk.min_y, chunk.height) != (self.min_y, self.height):
            raise ValueError("generator chunk dimension does not match encoder")
        if not chunk._sections and not chunk._biomes and chunk.biomes is None and not chunk._unknown_fluids:
            return self.empty_data
        return b''.join(self._encoded_sections(chunk))

    async def encode_chunk_async(self, chunk, work):
        """The optional pipeline yields between sections, using caller budgets."""
        if (chunk.min_y, chunk.height) != (self.min_y, self.height):
            raise ValueError('generator chunk dimension does not match encoder')
        if not chunk._sections and not chunk._biomes and chunk.biomes is None and not chunk._unknown_fluids:
            return self.empty_data
        output = []
        for section in self._encoded_sections(chunk):
            output.append(section)
            await work.pause()
        return b''.join(output)

    def _encoded_sections(self, chunk):
        biome_wires={}
        for si in range(self.section_count):
            section = chunk._sections.get(si)
            biome = chunk._biomes.get(si,chunk.biomes)
            fluid = chunk._unknown_fluids.get(si, section.fluids if section else 0)
            if section is None and not biome and not fluid:
                yield self.empty_section
                continue
            w = PacketWriter().write_short(section.nonair if section else 0).write_short(fluid)
            states = list(dict.fromkeys(v >> 1 for v, n in zip(section.palette, section.counts) if n)) if section else [0]
            if len(states) == 1:
                w.write_ubyte(0).write_varint(states[0])
            elif not self._write_compact_section(w,section):
                direct = len(states) > 256
                # 29873 registered 26.1 states -> 15 bits in the global palette.
                bits = 15 if direct else max(4, (len(states)-1).bit_length())
                w.write_ubyte(bits)
                indices = {state: i for i, state in enumerate(states)}
                if not direct:
                    w.write_varint(len(states))
                    for state in states:
                        w.write_varint(state)
                per_long = 64 // bits
                for start in range(0, 4096, per_long):
                    value = 0
                    for j in range(min(per_long, 4096-start)):
                        state = section.value(start+j) >> 1
                        value |= (state if direct else indices[state]) << (j*bits)
                    w.write_ulong(value)
            self._write_biomes(w, biome, biome_wires)
            yield w.getvalue()

    def decode_chunk(self, data):
        """Adapt legacy generator bytes, preserving biomes and aggregate fluids.

        Wet legacy sections are readable but not editable: aggregate fluid counts
        cannot identify waterlogged positions. Native ChunkBlocks avoids this.
        """
        from .blocks import BlockSection, ChunkBlocks, validate_state
        r = PacketReader(data)
        chunk = ChunkBlocks(self.min_y, self.height)
        for si in range(self.section_count):
            nonair, fluids = _section_counts(r)
            palette, offset, bits = _read_palette(r, 4096, 4, 8, 15)
            if not bits:
                section = BlockSection(palette[0])
            else:
                section = BlockSection()
                for position, index in _section_values(data, offset, bits):
                    if palette is not None and index >= len(palette):
                        raise ProtocolError("palette index out of bounds")
                    state = palette[index] if palette is not None else index
                    validate_state(state)
                    section.set(position, state)
            if section.nonair != nonair:
                raise ProtocolError("section nonair count does not match states")
            if section.bits or section.palette[0]:
                chunk._sections[si] = section
            if fluids:
                chunk._unknown_fluids[si] = fluids
            start = r.pos
            _read_palette(r, 64, 1, 3, self.biome_bits)
            biome = data[start:r.pos]
            from .biomes import BiomeSection
            BiomeSection.decode(biome,len(self.biome_ids))
            default = PacketWriter()
            self._write_biomes(default)
            if biome != default.getvalue():
                chunk._biomes[si] = biome
        if r.remaining():
            raise ProtocolError("trailing chunk section bytes")
        return chunk

    def select_blocks(self, data, kinds):
        """Yield local x/z, world y and a mapped kind for selected non-air states."""
        if data is self.empty_data:
            return
        reader = PacketReader(data)
        wanted = kinds.keys()
        empty = self.empty_section
        for section in range(self.section_count):
            if data.startswith(empty, reader.pos):
                reader.pos += len(empty)
                continue
            nonair, _ = _section_counts(reader)
            palette, offset, bits = _read_palette(reader, 4096, 4, 8, 15)
            _read_palette(reader, 64, 1, 3, self.biome_bits)
            if not nonair:
                continue
            y = self.min_y + section * 16
            if not bits:
                kind = kinds.get(palette[0])
                if kind is not None:
                    for index in range(4096):
                        yield index & 15, y + (index >> 8), index >> 4 & 15, kind
                continue
            selected = kinds
            if palette is not None:
                if wanted.isdisjoint(palette):
                    continue
                selected = {i: kinds[state] for i, state in enumerate(palette) if state in kinds}
            for index, entry in _section_values(data, offset, bits):
                kind = selected.get(entry)
                if kind is not None:
                    yield index & 15, y + (index >> 8), index >> 4 & 15, kind
        if reader.remaining():
            raise ProtocolError("trailing chunk section bytes")

    def _build_light(self):
        n = self.section_count + 2
        mask = (1 << n) - 1

        def bitset(w, value):
            longs = (value.bit_length() + 63) // 64
            w.write_varint(longs)
            for i in range(longs):
                w.write_ulong((value >> (64 * i)) & 0xFFFFFFFFFFFFFFFF)

        w = PacketWriter()
        bitset(w, mask if self.has_skylight else 0)
        bitset(w, 0)
        bitset(w, 0 if self.has_skylight else mask)
        bitset(w, mask)
        w.write_varint(n if self.has_skylight else 0)
        full = b"\xff" * 2048
        for _ in range(n if self.has_skylight else 0):
            w.write_byte_array(full)
        w.write_varint(0)
        return w.getvalue()
