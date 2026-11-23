"""Cooperative light solver: one48x48 halo, packed buffers, no voxel objects."""
from array import array
import asyncio
from dataclasses import dataclass
from functools import lru_cache
import sys
import time

from ..protocol.buffer import PacketWriter,PacketReader
from ..protocol.packets.play import ChunkDataAndLight
from .blocks import _expansion_tables

WIDTH = 48
PLANE = WIDTH * WIDTH
ZERO_LAYER = bytes(2048)
FULL_LAYER = b'\xff' * 2048
_SKY15 = bytes(15 - (value & 15) for value in range(256))
_AIR_DOWN = bytes(15 if value == 15 else max(0, value - 1) for value in range(256))
_EMISSION = bytes(value >> 4 for value in range(256))
_OFFSETS = (-PLANE, PLANE, -WIDTH, WIDTH, -1, 1)


def sample_light(raw,x,y,z,*,min_y=-64,height=384):
    """Read one sky/block nibble from a complete snapshot, without layer copies."""
    if any(type(v) is not int for v in (x,y,z,min_y,height)) or not 16<=height<=4096 or height%16 or not min_y<=y<min_y+height:
        raise ValueError('integer coordinates inside the dimension required')
    count=height//16+2;reader=PacketReader(raw);masks=[]
    for _ in range(4):
        words=reader.read_varint()
        if not 0<=words<=(count+63)//64:raise ValueError('invalid light mask length')
        mask=0
        for index in range(words):mask|=(reader.read_long()&0xffffffffffffffff)<<(index*64)
        if mask>>count:raise ValueError('light mask outside dimension')
        masks.append(mask)
    layer,ly=divmod(y-min_y+16,16);index=(ly*16+z%16)*16+x%16;values=[]
    for present,empty in ((masks[0],masks[2]),(masks[1],masks[3])):
        if present&empty or present|empty!=(1<<count)-1:raise ValueError('incomplete/overlapping light snapshot')
        arrays=reader.read_varint()
        if arrays!=present.bit_count():raise ValueError('light array/mask mismatch')
        ordinal=(present&((1<<layer)-1)).bit_count() if present&(1<<layer) else -1
        value=0
        for number in range(arrays):
            size=reader.read_varint()
            if size!=2048 or reader.remaining()<size:raise ValueError('invalid light layer size')
            if number==ordinal:value=raw[reader.pos+index//2]>>(4*(index&1))&15
            reader.pos+=size
        values.append(value)
    if reader.remaining():raise ValueError('trailing light snapshot bytes')
    return tuple(values)


@lru_cache(maxsize=8)
def _empty_metadata(height, heightmap_ids):
    per_word = 64 // height.bit_length()
    writer = PacketWriter().write_varint(len(heightmap_ids))
    for type_id in heightmap_ids:
        count = (256 + per_word - 1) // per_word
        writer.write_varint(type_id).write_varint(count).write_bytes(bytes(count * 8))
    return (0,) * (height // 16), writer.getvalue()


class CooperativeWork:
    """The caller may add a source-validity guard; no task/thread is created."""
    __slots__ = ('slice_seconds', 'last', 'guard')

    def __init__(self, work_ms=3., guard=None):
        self.slice_seconds = work_ms / 1000
        self.last = time.perf_counter()
        self.guard = guard

    async def pause(self):
        if self.guard is not None:
            self.guard()
        if time.perf_counter() - self.last >= self.slice_seconds:
            await asyncio.sleep(0)
            self.last = time.perf_counter()
            if self.guard is not None:
                self.guard()


@dataclass(frozen=True, slots=True)
class PreparedChunk:
    properties: tuple
    patterns: tuple
    section_data: bytes
    heightmaps: bytes
    emission_sections: int

    @property
    def byte_size(self):
        return (sys.getsizeof(self) + sys.getsizeof(self.properties) + sys.getsizeof(self.patterns)
                + sum(sys.getsizeof(value) for value in self.properties + self.patterns)
                + sys.getsizeof(self.section_data) + sys.getsizeof(self.heightmaps))


@dataclass(frozen=True, slots=True)
class LitChunk:
    section_data: bytes
    light_data: bytes
    heightmaps: bytes

    @property
    def byte_size(self):
        return sys.getsizeof(self) + sum(sys.getsizeof(value) for value in
            (self.section_data, self.light_data, self.heightmaps))

    def packet(self, cx, cz):
        return ChunkDataAndLight(cx, cz, self.section_data, self.light_data, self.heightmaps)


def _section_maps(section, tables):
    if section is None:
        return (0,) * len(tables)
    maps = [bytes(table[value >> 1] for value in section.palette) for table in tables]
    constants = []
    for values in maps:
        active = {value for value, count in zip(values, section.counts) if count}
        constants.append(next(iter(active)) if len(active) == 1 else None)
    if all(value is not None for value in constants):
        return tuple(constants)
    bits, indices = section.bits, section.data
    if bits < 8:
        while bits < 8:
            low, high = _expansion_tables(bits)
            expanded = bytearray(len(indices) * 2)
            expanded[::2], expanded[1::2] = indices.translate(low), indices.translate(high)
            indices, bits = expanded, bits * 2
    result = []
    for constant, values in zip(constants, maps):
        if constant is not None:
            result.append(constant)
        elif bits == 8:
            result.append(bytes(indices.translate(values.ljust(256, b'\0'))))
        else:
            result.append(bytes(values[section._index(index)] for index in range(4096)))
    return tuple(result)


async def prepare_chunk(chunk, encoder, data, work):
    if not chunk._sections:
        empty, maps = _empty_metadata(encoder.height, data.heightmap_ids)
        encoded = await encoder.encode_chunk_async(chunk, work)
        return PreparedChunk(empty, empty, encoded, maps, 0)
    properties, patterns, height_flags = [], [], []
    emission_sections = 0
    # Section references are copied before yielding. A mutable source is guarded
    # by the owning service; a changed build is discarded before publication.
    sections = dict(chunk._sections)
    for si in range(encoder.section_count):
        prop, pattern, flags = _section_maps(sections.get(si),
            (data.properties, data.state_patterns, data.heights))
        properties.append(prop)
        emits = prop >> 4 if isinstance(prop, int) else any(prop.translate(_EMISSION))
        if emits:
            emission_sections |= 1 << si
        patterns.append(pattern)
        height_flags.append(flags)
        await work.pause()
    heights = [array('H', [0]) * 256 for _ in range(3)]
    pending = bytearray([7]) * 256
    remaining = 256
    for si in range(encoder.section_count - 1, -1, -1):
        flags = height_flags[si]
        if not flags:
            continue
        for ly in range(15, -1, -1):
            value = si * 16 + ly + 1
            row = ly * 256
            for column in range(256):
                need = pending[column]
                if not need:
                    continue
                hit = need & (flags if isinstance(flags, int) else flags[row + column])
                if not hit:
                    continue
                for index, bit in enumerate((1, 2, 4)):
                    if hit & bit:
                        heights[index][column] = value
                pending[column] &= ~hit
                if not pending[column]:
                    remaining -= 1
            if not remaining:
                break
        await work.pause()
        if not remaining:
            break
    w = PacketWriter().write_varint(len(heights))
    bits = encoder.height.bit_length()
    per_word = 64 // bits
    for type_id, values in zip(data.heightmap_ids, heights):
        w.write_varint(type_id).write_varint((256 + per_word - 1) // per_word)
        for first in range(0, 256, per_word):
            word = sum(value << (index * bits)
                       for index, value in enumerate(values[first:first + per_word]))
            w.write_ulong(word)
    section_data = await encoder.encode_chunk_async(chunk, work)
    await work.pause()
    return PreparedChunk(tuple(properties), tuple(patterns), section_data, w.getvalue(), emission_sections)


def _bitset(w, bits):
    count = (bits.bit_length() + 63) // 64
    w.write_varint(count)
    for index in range(count):
        w.write_ulong(bits >> (index * 64) & 0xffffffffffffffff)


def encode_light(sky, block):
    """Complete native light snapshot, including explicit empty-layer masks."""
    if len(sky) != len(block):
        raise ValueError('light layer counts differ')
    groups = []
    for layers in (sky, block):
        full = empty = 0
        arrays = []
        for index, layer in enumerate(layers):
            if layer is None or layer == ZERO_LAYER:
                empty |= 1 << index
            elif len(layer) == 2048:
                full |= 1 << index
                arrays.append(layer)
            else:
                raise ValueError('light layer must contain2048 packed bytes')
        groups.append((full, empty, arrays))
    w = PacketWriter()
    for mask in (groups[0][0], groups[1][0], groups[0][1], groups[1][1]):
        _bitset(w, mask)
    for _, _, arrays in groups:
        w.write_varint(len(arrays))
        for layer in arrays:
            w.write_byte_array(layer)
    return w.getvalue()


class LightEngine:
    """Exact state predicates and face edges, with a16-block horizontal halo.

    Work is bounded by the dimension and max_cells. A full result is recomputed
    after edits; incremental native chunk scheduling is not simulated here.
    """
    def __init__(self, data, *, max_cells=2_000_000):
        self.data = data
        self.max_cells = max_cells

    @staticmethod
    def _band(chunks, count, has_skylight):
        # Uniform sections outside the interesting band have known light.
        # A complete16-high opaque slab cuts off sunlight below it. Mixed air
        # below a floating roof remains interesting all the way down.
        state = 15 if has_skylight else 0
        uniform = [0] * (count + 2)
        if not has_skylight:
            sources = 0
            for chunk in chunks:
                sources |= chunk.emission_sections
            if not sources:
                return None, uniform
            first = (sources & -sources).bit_length() - 1
            last = sources.bit_length() - 1
            return (max(0, first), min(count + 1, last + 2)), uniform
        interesting = []
        for layer in range(count + 1, -1, -1):
            si = layer - 1
            props = [chunk.properties[si] if 0 <= si < count else 0 for chunk in chunks]
            patterns = [chunk.patterns[si] if 0 <= si < count else 0 for chunk in chunks]
            same = isinstance(props[0], int) and all(value == props[0] for value in props)
            plain = all(isinstance(value, int) and not value for value in patterns)
            if same and plain and props[0] in (0, 15):
                if props[0] == 15:
                    state = 0
                elif state == -1:
                    interesting.append(layer)
                uniform[layer] = max(0, state)
            else:
                interesting.append(layer)
                if has_skylight:
                    state = 0 if same and plain and props[0] & 15 else -1
        if not interesting:
            return None, uniform
        return (max(0, min(interesting) - 1), min(count + 1, max(interesting) + 1)), uniform

    @staticmethod
    async def _fill(chunks, first, last, count, work, *, patterns=False):
        height = (last - first + 1) * 16
        volume = bytearray(height * PLANE)
        for index, chunk in enumerate(chunks):
            dx, dz = index % 3 * 16, index // 3 * 16
            source = chunk.patterns if patterns else chunk.properties
            for layer in range(first, last + 1):
                si = layer - 1
                values = source[si] if 0 <= si < count else 0
                if isinstance(values, int) and not values:
                    continue
                constant = bytes((values,)) * 16 if isinstance(values, int) else None
                for y in range(16):
                    target = ((layer - first) * 16 + y) * PLANE + dz * WIDTH + dx
                    for z in range(16):
                        row = (y * 16 + z) * 16
                        volume[target:target + 16] = constant if constant is not None else values[row:row + 16]
                        target += WIDTH
                await work.pause()
        return volume

    async def _direct_sky(self, properties, shapes, initial, work):
        result = bytearray(len(properties))
        current = bytearray([initial]) * PLANE
        previous = bytearray(PLANE) if shapes is not None else None
        for first in range(len(properties) - PLANE, -1, -PLANE):
            row = properties[first:first + PLANE]
            if shapes is None:
                if current.count(15) == PLANE:
                    current = row.translate(_SKY15)
                elif row.count(0) == PLANE:
                    current = current.translate(_AIR_DOWN)
                else:
                    current = bytearray(max(0, value - ((prop & 15) or 1))
                                        if not (value == 15 and not prop & 15) else 15
                                        for value, prop in zip(current, row))
            else:
                patterns = shapes[first:first + PLANE]
                for column in range(PLANE):
                    value, damp = current[column], row[column] & 15
                    if damp == 15 or self.data.occludes(previous[column], patterns[column], 0):
                        current[column] = 0
                    elif value != 15 or damp:
                        current[column] = max(0, value - (damp or 1))
                previous = patterns
            result[first:first + PLANE] = current
            await work.pause()
            if not any(current):
                break
        return result

    @staticmethod
    def _boundary(index, size):
        row = index % PLANE
        x, z = row % WIDTH, row // WIDTH
        return ((index < PLANE) | ((index >= size - PLANE) << 1)
                | ((z == 0) << 2) | ((z == WIDTH - 1) << 3)
                | ((x == 0) << 4) | ((x == WIDTH - 1) << 5))

    async def _flood(self, light, properties, shapes, work, *, sky=False):
        size = len(light)
        queued = bytearray(size)
        queue = array('I')
        for index in range(size):
            if index % 1024 == 0:
                await work.pause()
            if sky:
                damp = properties[index] & 15
                if light[index] == 15 or damp == 15:
                    continue
                best = light[index]
                boundary = self._boundary(index, size)
                for direction, offset in enumerate(_OFFSETS):
                    if boundary & 1 << direction:
                        continue
                    source = index + offset
                    value = light[source]
                    candidate = 15 if direction == 1 and value == 15 and not damp else value - (damp or 1)
                    if candidate > best and (shapes is None or not self.data.occludes(
                            shapes[source], shapes[index], direction ^ 1)):
                        best = candidate
                if best <= light[index]:
                    continue
                light[index] = best
            if light[index] > 1:
                queued[index] = 1
                queue.append(index)
        head = processed = 0
        while head < len(queue):
            index = queue[head]
            head += 1
            queued[index] = 0
            value = light[index]
            boundary = self._boundary(index, size)
            for direction, offset in enumerate(_OFFSETS):
                if boundary & 1 << direction:
                    continue
                target = index + offset
                damp = properties[target] & 15
                candidate = 15 if sky and direction == 0 and value == 15 and not damp else value - (damp or 1)
                if candidate <= light[target]:
                    continue
                if shapes is not None and self.data.occludes(shapes[index], shapes[target], direction):
                    continue
                light[target] = candidate
                if candidate > 1 and not queued[target]:
                    queued[target] = 1
                    queue.append(target)
            if head >= 2048 and head * 2 >= len(queue):
                del queue[:head]
                head = 0
            processed += 1
            if processed % 1024 == 0:
                await work.pause()

    @staticmethod
    def _packed_layer(volume, first_y):
        values = bytearray(4096)
        at = 0
        for y in range(first_y, first_y + 16):
            source = y * PLANE + 16 * WIDTH + 16
            for z in range(16):
                values[at:at + 16] = volume[source:source + 16]
                source += WIDTH
                at += 16
        if values.count(0) == 4096:
            return None
        if values.count(15) == 4096:
            return FULL_LAYER
        return bytes(a | b << 4 for a, b in zip(values[::2], values[1::2]))

    async def solve(self, chunks, encoder, work):
        """Nine PreparedChunks in z-major order; center is index4."""
        if len(chunks) != 9:
            raise ValueError('lighting requires a3x3 chunk halo')
        band, uniform = self._band(chunks, encoder.section_count, encoder.has_skylight)
        count = encoder.section_count + 2
        sky = [FULL_LAYER if value else None for value in uniform]
        block = [None] * count
        if band is not None:
            first, last = band
            cells = (last - first + 1) * 16 * PLANE
            if cells > self.max_cells:
                raise MemoryError('lighting work volume exceeds max_cells')
            properties = await self._fill(chunks, first, last, encoder.section_count, work)
            await work.pause()
            complex_shapes = any(any(value if isinstance(value, bytes) else (value,))
                for chunk in chunks for value in chunk.patterns[max(0, first - 1):min(encoder.section_count, last)])
            shapes = await self._fill(chunks, first, last, encoder.section_count, work, patterns=True) if complex_shapes else None
            await work.pause()
            skylight = None
            if encoder.has_skylight:
                initial = uniform[last + 1] if last + 1 < count else 15
                skylight = await self._direct_sky(properties, shapes, initial, work)
                await self._flood(skylight, properties, shapes, work, sky=True)
            emission = properties.translate(_EMISSION)
            blocklight = None
            if any(emission):
                blocklight = emission
                await self._flood(blocklight, properties, shapes, work)
            for layer in range(first, last + 1):
                sky[layer] = self._packed_layer(skylight, (layer - first) * 16) if skylight is not None else None
                block[layer] = self._packed_layer(blocklight, (layer - first) * 16) if blocklight is not None else None
                await work.pause()
        center = chunks[4]
        shared = band is None and (not encoder.has_skylight or all(value == 15 for value in uniform))
        wire = encoder.light_data if shared else encode_light(sky, block)
        return LitChunk(center.section_data, wire, center.heightmaps)
