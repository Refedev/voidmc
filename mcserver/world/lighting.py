"""Cooperative light solver: one48x48 halo, packed buffers, no voxel objects."""
from array import array
import asyncio
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import re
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
_DAMP = bytes(value & 15 for value in range(256))
_STEP_DAMP = bytes((value & 15) or 1 for value in range(256))
_SKY_STEP = bytes(
    15 if ((key >> 4) == 15 and (key & 15) == 0) else max(0, (key >> 4) - ((key & 15) or 1))
    for key in range(256)
)
_BLOCK_SEED_RE = re.compile(rb'[\x02-\x0f]')
_NONZERO_RE = re.compile(rb'[^\x00]')
_LEVEL_GUARD = int.from_bytes(b'\x7f' * PLANE, 'little')
_HIGH_BITS = int.from_bytes(b'\x80' * PLANE, 'little')
_EAST = int.from_bytes((b'\x80' * (WIDTH - 1) + b'\x00') * WIDTH, 'little')
_WEST = _EAST << 8
_SOUTH = int.from_bytes(b'\x80' * (PLANE - WIDTH), 'little')
_NORTH = _SOUTH << (8 * WIDTH)
# Every horizontal step costs at least one, even for full-strength skylight.
# Only the middle 16x16 columns are sent to the client.
_CENTER_DISTANCE = bytes(max(16 - x, x - 31, 0) + max(16 - z, z - 31, 0)
                         for z in range(WIDTH) for x in range(WIDTH))
_DISTANCE_LANES = int.from_bytes(_CENTER_DISTANCE, 'little')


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


def _compute_heightmaps(height_flags, section_count, height, heightmap_ids):
    heights = [array('H', [0]) * 256 for _ in range(3)]
    pending = bytearray([7]) * 256
    active = list(range(256))
    h0, h1, h2 = heights
    for si in range(section_count - 1, -1, -1):
        flags = height_flags[si]
        if not flags:
            continue
        if isinstance(flags, int):
            value = si * 16 + 16
            nxt = []
            for col in active:
                need = pending[col]
                hit = need & flags
                if hit:
                    if hit & 1: h0[col] = value
                    if hit & 2: h1[col] = value
                    if hit & 4: h2[col] = value
                    rem = need & ~hit
                    pending[col] = rem
                    if rem:
                        nxt.append(col)
                else:
                    nxt.append(col)
            active = nxt
            if not active:
                break
            continue
        base = si * 16 + 1
        for ly in range(15, -1, -1):
            value = base + ly
            row = ly * 256
            nxt = []
            for col in active:
                need = pending[col]
                hit = need & flags[row + col]
                if hit:
                    if hit & 1: h0[col] = value
                    if hit & 2: h1[col] = value
                    if hit & 4: h2[col] = value
                    rem = need & ~hit
                    pending[col] = rem
                    if rem:
                        nxt.append(col)
                else:
                    nxt.append(col)
            active = nxt
            if not active:
                break
        if not active:
            break
    w = PacketWriter().write_varint(len(heights))
    bits = height.bit_length()
    per_word = 64 // bits
    for type_id, values in zip(heightmap_ids, heights):
        w.write_varint(type_id).write_varint((256 + per_word - 1) // per_word)
        for first in range(0, 256, per_word):
            word = 0
            for index, value in enumerate(values[first:first + per_word]):
                word |= value << (index * bits)
            w.write_ulong(word)
    return w.getvalue()


def prepare_chunk_sync(chunk, encoder, data):
    """Synchronous bit-exact chunk preparation for off-thread worker pools."""
    if not chunk._sections:
        empty, maps = _empty_metadata(encoder.height, data.heightmap_ids)
        return PreparedChunk(empty, empty, encoder.encode_chunk(chunk), maps, 0)
    properties, patterns, height_flags = [], [], []
    emission_sections = 0
    sections = chunk._sections
    tables = (data.properties, data.state_patterns, data.heights)
    for si in range(encoder.section_count):
        prop, pattern, flags = _section_maps(sections.get(si), tables)
        properties.append(prop)
        emits = prop >> 4 if isinstance(prop, int) else any(prop.translate(_EMISSION))
        if emits:
            emission_sections |= 1 << si
        patterns.append(pattern)
        height_flags.append(flags)
    maps = _compute_heightmaps(height_flags, encoder.section_count, encoder.height, data.heightmap_ids)
    section_data = encoder.encode_chunk(chunk)
    return PreparedChunk(tuple(properties), tuple(patterns), section_data, maps, emission_sections)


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
    tables = (data.properties, data.state_patterns, data.heights)
    for si in range(encoder.section_count):
        prop, pattern, flags = _section_maps(sections.get(si), tables)
        properties.append(prop)
        emits = prop >> 4 if isinstance(prop, int) else any(prop.translate(_EMISSION))
        if emits:
            emission_sections |= 1 << si
        patterns.append(pattern)
        height_flags.append(flags)
        await work.pause()
    maps = _compute_heightmaps(height_flags, encoder.section_count, encoder.height, data.heightmap_ids)
    await work.pause()
    section_data = await encoder.encode_chunk_async(chunk, work)
    await work.pause()
    return PreparedChunk(tuple(properties), tuple(patterns), section_data, maps, emission_sections)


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
    def _fill_layers(chunks, first, last, count, volume, patterns):
        # Interleave three adjacent sections in 8-byte units. Each 16-byte
        # row occupies two consecutive words out of six, with no byte swaps.
        stripe = array('Q', [0]) * (4096 * 3 // 8)
        columns = [chunk.patterns if patterns else chunk.properties for chunk in chunks]
        for layer in range(max(first, 1), min(last, count) + 1):
            for z in range(3):
                values = [columns[3 * z + x][layer - 1] for x in range(3)]
                if not any(values):
                    continue
                for x, value in enumerate(values):
                    if isinstance(value, int):
                        value = bytes((value,)) * 4096
                    words = array('Q', value)
                    stripe[2*x::6] = words[::2]
                    stripe[2*x+1::6] = words[1::2]
                base = (layer - first) * 16 * PLANE + z * WIDTH * 16
                for row in range(0, len(stripe), WIDTH * 16 // 8):
                    volume[base:base + WIDTH * 16] = stripe[row:row + WIDTH * 16 // 8].tobytes()
                    base += PLANE
                yield

    @staticmethod
    def _fill_sync(chunks, first, last, count, *, patterns=False):
        volume = bytearray((last - first + 1) * 16 * PLANE)
        for _ in LightEngine._fill_layers(chunks, first, last, count, volume, patterns):
            pass
        return volume

    @staticmethod
    async def _fill(chunks, first, last, count, work, *, patterns=False):
        volume = bytearray((last - first + 1) * 16 * PLANE)
        for _ in LightEngine._fill_layers(chunks, first, last, count, volume, patterns):
            await work.pause()
        return volume

    @staticmethod
    def _step_sky_plane(current, row):
        if current.count(15) == PLANE:
            return row.translate(_SKY15)
        if row.count(0) == PLANE:
            return current.translate(_AIR_DOWN)
        damp_row = row.translate(_DAMP)
        if damp_row.count(15) == PLANE:
            return bytearray(PLANE)
        indices = (int.from_bytes(current, 'little') << 4) | int.from_bytes(damp_row, 'little')
        return indices.to_bytes(PLANE, 'little').translate(_SKY_STEP)

    def _sky_planes(self, properties, shapes, initial):
        current = bytes([initial]) * PLANE
        above = 0
        for first in range(len(properties) - PLANE, -1, -PLANE):
            row = properties[first:first + PLANE]
            current = self._step_sky_plane(current, row)
            if shapes is not None:
                # Only nonempty face pairs can block an otherwise lit column.
                below = int.from_bytes(shapes[first:first + PLANE], 'little')
                if above or below:
                    occludes = self.data.occludes
                    current = bytearray(current)
                    for match in _NONZERO_RE.finditer((above | below).to_bytes(PLANE, 'little')):
                        column = match.start()
                        idx = first + column
                        source = shapes[idx + PLANE] if above else 0
                        if current[column] and occludes(source, shapes[idx], 0):
                            current[column] = 0
                above = below
            if current.count(0) == PLANE:
                break
            yield first, current

    def _direct_sky_sync(self, properties, shapes, initial):
        result = bytearray(len(properties))
        for first, current in self._sky_planes(properties, shapes, initial):
            result[first:first + PLANE] = current
        return result

    async def _direct_sky(self, properties, shapes, initial, work):
        result = bytearray(len(properties))
        for first, current in self._sky_planes(properties, shapes, initial):
            result[first:first + PLANE] = current
            await work.pause()
        return result

    @staticmethod
    def _seed_queue(light, properties, sky):
        size = len(light)
        queued = bytearray(size)
        queue = deque()
        append = queue.append
        # Seed sources that can improve a neighbour. The flood checks faces.
        for off in range(0, size, PLANE):
            plane = light[off:off + PLANE]
            lit = PLANE - plane.count(0)
            if not lit or (sky and plane.count(15) == PLANE):
                continue
            if not sky and lit <= 32:
                # A few torches are cheaper to visit individually.
                for match in _BLOCK_SEED_RE.finditer(plane):
                    col = match.start()
                    if plane[col] > _CENTER_DISTANCE[col]:
                        queued[off + col] = 1
                        append(off + col)
                continue
            levels = int.from_bytes(plane, 'little')
            cost = properties[off:off + PLANE].translate(_STEP_DAMP)
            target = levels + int.from_bytes(cost, 'little')
            # Each byte computes 127 + source - (destination + attenuation).
            # Range 97..142 prevents carry/borrow. Bit 7 means an improvement.
            # Masks also exclude row wraps and the outer faces of the halo.
            source = _LEVEL_GUARD + levels
            seeds = (((source - (target >> 8)) & _EAST)
                     | ((source - (target << 8)) & _WEST)
                     | ((source - (target >> (8 * WIDTH))) & _SOUTH)
                     | ((source - (target << (8 * WIDTH))) & _NORTH))
            # Direct sky already satisfies every vertical edge: it decreases
            # downward and cannot brighten a cell above. Emission can do both.
            if not sky:
                for other in (off - PLANE, off + PLANE):
                    if 0 <= other < size:
                        cost = properties[other:other + PLANE].translate(_STEP_DAMP)
                        target = (int.from_bytes(light[other:other + PLANE], 'little')
                                  + int.from_bytes(cost, 'little'))
                        seeds |= (source - target) & _HIGH_BITS
            seeds &= source - _DISTANCE_LANES
            if seeds:
                for match in _NONZERO_RE.finditer(seeds.to_bytes(PLANE, 'little')):
                    idx = off + match.start()
                    queued[idx] = 1
                    append(idx)
        return queued, queue

    def _flood_sync(self, light, properties, shapes, *, sky=False):
        for _ in self._propagate(light, properties, shapes, sky):
            pass

    async def _flood(self, light, properties, shapes, work, *, sky=False):
        for _ in self._propagate(light, properties, shapes, sky):
            await work.pause()

    def _propagate(self, light, properties, shapes, sky):
        # At distance >= level the strongest possible contribution to the
        # center is zero. This also excludes all outer rows (distance >= 16)
        # before taking +/-1 or +/-WIDTH, since levels never exceed 15.
        size = len(light)
        queued, queue = self._seed_queue(light, properties, sky)
        yield
        if not queue:
            return
        popleft = queue.popleft
        append = queue.append
        limit_y = size - PLANE
        processed = 0
        if shapes is None:
            while queue:
                processed += 1
                if (processed & 1023) == 0:
                    yield
                idx = popleft()
                queued[idx] = 0
                val = light[idx]
                if val <= _CENTER_DISTANCE[idx % PLANE]:
                    continue
                if idx >= PLANE:
                    t = idx - PLANE
                    d = properties[t] & 15
                    cand = 15 if (sky and val == 15 and not d) else val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if idx < limit_y:
                    t = idx + PLANE
                    d = properties[t] & 15
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                t = idx - WIDTH
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t]:
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
                t = idx + WIDTH
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t]:
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
                t = idx - 1
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t]:
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
                t = idx + 1
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t]:
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
        else:
            occludes = self.data.occludes
            while queue:
                processed += 1
                if (processed & 1023) == 0:
                    yield
                idx = popleft()
                queued[idx] = 0
                val = light[idx]
                sh_idx = shapes[idx]
                if val <= _CENTER_DISTANCE[idx % PLANE]:
                    continue
                if idx >= PLANE:
                    t = idx - PLANE
                    d = properties[t] & 15
                    cand = 15 if (sky and val == 15 and not d) else val - (d if d else 1)
                    if cand > light[t] and (not (sh_idx or shapes[t]) or not occludes(sh_idx, shapes[t], 0)):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if idx < limit_y:
                    t = idx + PLANE
                    d = properties[t] & 15
                    cand = val - (d if d else 1)
                    if cand > light[t] and (not (sh_idx or shapes[t]) or not occludes(sh_idx, shapes[t], 1)):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                t = idx - WIDTH
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t] and (not (sh_idx or shapes[t]) or not occludes(sh_idx, shapes[t], 2)):
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
                t = idx + WIDTH
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t] and (not (sh_idx or shapes[t]) or not occludes(sh_idx, shapes[t], 3)):
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
                t = idx - 1
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t] and (not (sh_idx or shapes[t]) or not occludes(sh_idx, shapes[t], 4)):
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)
                t = idx + 1
                d = properties[t] & 15
                cand = val - (d if d else 1)
                if cand > light[t] and (not (sh_idx or shapes[t]) or not occludes(sh_idx, shapes[t], 5)):
                    light[t] = cand
                    if cand > 1 and not queued[t]:
                        queued[t] = 1
                        append(t)

    @staticmethod
    def _packed_layer(volume, first_y):
        # Reverse the row interleaving in _fill_layers for the middle chunk.
        stripe = array('Q')
        for y in range(first_y, first_y + 16):
            source = y * PLANE + 16 * WIDTH
            stripe.frombytes(volume[source:source + 16 * WIDTH])
        words = array('Q', [0]) * (4096 // 8)
        words[::2], words[1::2] = stripe[2::6], stripe[3::6]
        values = words.tobytes()
        if values.count(0) == 4096:
            return None
        if values.count(15) == 4096:
            return FULL_LAYER
        packed = int.from_bytes(values[::2], 'little') | (int.from_bytes(values[1::2], 'little') << 4)
        return packed.to_bytes(2048, 'little')

    def solve_sync(self, chunks, encoder):
        """Synchronous bit-exact solve for off-thread worker pools."""
        wire = self.solve_light_sync(chunks, encoder)
        center = chunks[4]
        return LitChunk(center.section_data, wire, center.heightmaps)

    def solve_light_sync(self, chunks, encoder):
        """Solve only light, independent of section payloads and heightmaps."""
        if len(chunks) != 9:
            raise ValueError('lighting requires a 3x3 chunk halo')
        band, uniform = self._band(chunks, encoder.section_count, encoder.has_skylight)
        count = encoder.section_count + 2
        sky = [FULL_LAYER if value else None for value in uniform]
        block = [None] * count
        if band is not None:
            first, last = band
            cells = (last - first + 1) * 16 * PLANE
            if cells > self.max_cells:
                raise MemoryError('lighting work volume exceeds max_cells')
            properties = self._fill_sync(chunks, first, last, encoder.section_count)
            complex_shapes = any(any(value if isinstance(value, bytes) else (value,))
                for chunk in chunks for value in chunk.patterns[max(0, first - 1):min(encoder.section_count, last)])
            shapes = self._fill_sync(chunks, first, last, encoder.section_count, patterns=True) if complex_shapes else None
            # Finish and release sky before allocating a second light volume.
            if encoder.has_skylight:
                initial = uniform[last + 1] if last + 1 < count else 15
                skylight = self._direct_sky_sync(properties, shapes, initial)
                self._flood_sync(skylight, properties, shapes, sky=True)
                for layer in range(first, last + 1):
                    sky[layer] = self._packed_layer(skylight, (layer - first) * 16)
                del skylight
            if any(chunk.emission_sections for chunk in chunks):
                blocklight = properties.translate(_EMISSION)
                self._flood_sync(blocklight, properties, shapes)
                for layer in range(first, last + 1):
                    block[layer] = self._packed_layer(blocklight, (layer - first) * 16)
        shared = band is None and (not encoder.has_skylight or all(value == 15 for value in uniform))
        return encoder.light_data if shared else encode_light(sky, block)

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
            # Finish and release sky before allocating a second light volume.
            if encoder.has_skylight:
                initial = uniform[last + 1] if last + 1 < count else 15
                skylight = await self._direct_sky(properties, shapes, initial, work)
                await self._flood(skylight, properties, shapes, work, sky=True)
                for layer in range(first, last + 1):
                    sky[layer] = self._packed_layer(skylight, (layer - first) * 16)
                    await work.pause()
                del skylight
            if any(chunk.emission_sections for chunk in chunks):
                blocklight = properties.translate(_EMISSION)
                await self._flood(blocklight, properties, shapes, work)
                for layer in range(first, last + 1):
                    block[layer] = self._packed_layer(blocklight, (layer - first) * 16)
                    await work.pause()
        center = chunks[4]
        shared = band is None and (not encoder.has_skylight or all(value == 15 for value in uniform))
        wire = encoder.light_data if shared else encode_light(sky, block)
        return LitChunk(center.section_data, wire, center.heightmaps)
