"""Cooperative light solver: one48x48 halo, packed buffers, no voxel objects."""
from array import array
import asyncio
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from operator import or_ as _or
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
_SHIFT4 = bytes((value << 4) & 0xF0 for value in range(256))
_SKY_STEP = bytes(
    15 if ((key >> 4) == 15 and (key & 15) == 0) else max(0, (key >> 4) - ((key & 15) or 1))
    for key in range(256)
)
_BLOCK_SEED_RE = re.compile(rb'[\x02-\x0f]')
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
    def _fill_sync(chunks, first, last, count, *, patterns=False):
        height = (last - first + 1) * 16
        volume = bytearray(height * PLANE)
        for index, chunk in enumerate(chunks):
            dx, dz = index % 3 * 16, index // 3 * 16
            source = chunk.patterns if patterns else chunk.properties
            base_xz = dz * WIDTH + dx
            for layer in range(first, last + 1):
                si = layer - 1
                values = source[si] if 0 <= si < count else 0
                if isinstance(values, int):
                    if not values:
                        continue
                    constant = bytes((values,)) * 16
                    layer_base = (layer - first) * 16 * PLANE + base_xz
                    for y in range(16):
                        target = layer_base + y * PLANE
                        for _ in range(16):
                            volume[target:target + 16] = constant
                            target += WIDTH
                else:
                    layer_base = (layer - first) * 16 * PLANE + base_xz
                    row = 0
                    for y in range(16):
                        target = layer_base + y * PLANE
                        for _ in range(16):
                            volume[target:target + 16] = values[row:row + 16]
                            target += WIDTH
                            row += 16
        return volume

    @staticmethod
    async def _fill(chunks, first, last, count, work, *, patterns=False):
        height = (last - first + 1) * 16
        volume = bytearray(height * PLANE)
        for index, chunk in enumerate(chunks):
            dx, dz = index % 3 * 16, index // 3 * 16
            source = chunk.patterns if patterns else chunk.properties
            base_xz = dz * WIDTH + dx
            for layer in range(first, last + 1):
                si = layer - 1
                values = source[si] if 0 <= si < count else 0
                if isinstance(values, int):
                    if not values:
                        continue
                    constant = bytes((values,)) * 16
                    layer_base = (layer - first) * 16 * PLANE + base_xz
                    for y in range(16):
                        target = layer_base + y * PLANE
                        for _ in range(16):
                            volume[target:target + 16] = constant
                            target += WIDTH
                else:
                    layer_base = (layer - first) * 16 * PLANE + base_xz
                    row = 0
                    for y in range(16):
                        target = layer_base + y * PLANE
                        for _ in range(16):
                            volume[target:target + 16] = values[row:row + 16]
                            target += WIDTH
                            row += 16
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
        return bytearray(bytes(map(_or, current.translate(_SHIFT4), damp_row)).translate(_SKY_STEP))

    def _direct_sky_sync(self, properties, shapes, initial):
        result = bytearray(len(properties))
        current = bytearray([initial]) * PLANE
        previous = bytearray(PLANE) if shapes is not None else None
        occludes = self.data.occludes if shapes is not None else None
        for first in range(len(properties) - PLANE, -1, -PLANE):
            row = properties[first:first + PLANE]
            if shapes is None:
                current = self._step_sky_plane(current, row)
            else:
                patterns = shapes[first:first + PLANE]
                for column in range(PLANE):
                    value, damp = current[column], row[column] & 15
                    if damp == 15 or occludes(previous[column], patterns[column], 0):
                        current[column] = 0
                    elif value != 15 or damp:
                        v = value - (damp or 1)
                        current[column] = v if v > 0 else 0
                previous = patterns
            result[first:first + PLANE] = current
            if not any(current):
                break
        return result

    async def _direct_sky(self, properties, shapes, initial, work):
        result = bytearray(len(properties))
        current = bytearray([initial]) * PLANE
        previous = bytearray(PLANE) if shapes is not None else None
        occludes = self.data.occludes if shapes is not None else None
        for first in range(len(properties) - PLANE, -1, -PLANE):
            row = properties[first:first + PLANE]
            if shapes is None:
                current = self._step_sky_plane(current, row)
            else:
                patterns = shapes[first:first + PLANE]
                for column in range(PLANE):
                    value, damp = current[column], row[column] & 15
                    if damp == 15 or occludes(previous[column], patterns[column], 0):
                        current[column] = 0
                    elif value != 15 or damp:
                        v = value - (damp or 1)
                        current[column] = v if v > 0 else 0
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

    def _seed_queue(self, light, properties, damp_vol, shapes, sky):
        size = len(light)
        queued = bytearray(size)
        queue = deque()
        append = queue.append
        if not sky:
            for match in _BLOCK_SEED_RE.finditer(light):
                idx = match.start()
                queued[idx] = 1
                append(idx)
            return queued, queue

        nplanes = size // PLANE
        non_zero = [any(light[off:off + PLANE]) for off in range(0, size, PLANE)]
        occludes = self.data.occludes if shapes is not None else None
        limit_y = size - PLANE
        for p in range(nplanes):
            off = p * PLANE
            if not non_zero[p] and (p == 0 or not non_zero[p - 1]) and (p + 1 == nplanes or not non_zero[p + 1]):
                continue
            plane_l = light[off:off + PLANE]
            if plane_l.count(15) == PLANE:
                continue
            if damp_vol[off:off + PLANE].count(15) == PLANE:
                continue
            has_down = off >= PLANE
            has_up = off < limit_y
            if shapes is None:
                for z in range(WIDTH):
                    row_off = off + z * WIDTH
                    has_n = z > 0
                    has_s = z < WIDTH - 1
                    for x in range(WIDTH):
                        idx = row_off + x
                        cur = light[idx]
                        if cur == 15:
                            continue
                        damp = damp_vol[idx]
                        if damp == 15:
                            continue
                        step = damp if damp else 1
                        best = cur
                        if has_down:
                            cand = light[idx - PLANE] - step
                            if cand > best:
                                best = cand
                        if has_up:
                            uv = light[idx + PLANE]
                            cand = 15 if (uv == 15 and not damp) else uv - step
                            if cand > best:
                                best = cand
                        if has_n:
                            cand = light[idx - WIDTH] - step
                            if cand > best:
                                best = cand
                        if has_s:
                            cand = light[idx + WIDTH] - step
                            if cand > best:
                                best = cand
                        if x > 0:
                            cand = light[idx - 1] - step
                            if cand > best:
                                best = cand
                        if x < WIDTH - 1:
                            cand = light[idx + 1] - step
                            if cand > best:
                                best = cand
                        if best > cur:
                            light[idx] = best
                            if best > 1:
                                queued[idx] = 1
                                append(idx)
            else:
                for z in range(WIDTH):
                    row_off = off + z * WIDTH
                    has_n = z > 0
                    has_s = z < WIDTH - 1
                    for x in range(WIDTH):
                        idx = row_off + x
                        cur = light[idx]
                        if cur == 15:
                            continue
                        damp = damp_vol[idx]
                        if damp == 15:
                            continue
                        step = damp if damp else 1
                        sh_idx = shapes[idx]
                        best = cur
                        if has_down:
                            src = idx - PLANE
                            cand = light[src] - step
                            if cand > best and not occludes(shapes[src], sh_idx, 1):
                                best = cand
                        if has_up:
                            src = idx + PLANE
                            uv = light[src]
                            cand = 15 if (uv == 15 and not damp) else uv - step
                            if cand > best and not occludes(shapes[src], sh_idx, 0):
                                best = cand
                        if has_n:
                            src = idx - WIDTH
                            cand = light[src] - step
                            if cand > best and not occludes(shapes[src], sh_idx, 3):
                                best = cand
                        if has_s:
                            src = idx + WIDTH
                            cand = light[src] - step
                            if cand > best and not occludes(shapes[src], sh_idx, 2):
                                best = cand
                        if x > 0:
                            src = idx - 1
                            cand = light[src] - step
                            if cand > best and not occludes(shapes[src], sh_idx, 5):
                                best = cand
                        if x < WIDTH - 1:
                            src = idx + 1
                            cand = light[src] - step
                            if cand > best and not occludes(shapes[src], sh_idx, 4):
                                best = cand
                        if best > cur:
                            light[idx] = best
                            if best > 1:
                                queued[idx] = 1
                                append(idx)
        return queued, queue

    def _flood_sync(self, light, properties, shapes, *, sky=False, damp_vol=None):
        size = len(light)
        if damp_vol is None:
            damp_vol = properties.translate(_DAMP)
        queued, queue = self._seed_queue(light, properties, damp_vol, shapes, sky)
        if not queue:
            return
        popleft = queue.popleft
        append = queue.append
        limit_y = size - PLANE
        if shapes is None:
            while queue:
                idx = popleft()
                queued[idx] = 0
                val = light[idx]
                row = idx % PLANE
                z = row // WIDTH
                x = row - z * WIDTH
                if idx >= PLANE:
                    t = idx - PLANE
                    d = damp_vol[t]
                    cand = 15 if (sky and val == 15 and not d) else val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if idx < limit_y:
                    t = idx + PLANE
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z > 0:
                    t = idx - WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z < WIDTH - 1:
                    t = idx + WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x > 0:
                    t = idx - 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x < WIDTH - 1:
                    t = idx + 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
        else:
            occludes = self.data.occludes
            while queue:
                idx = popleft()
                queued[idx] = 0
                val = light[idx]
                sh_idx = shapes[idx]
                row = idx % PLANE
                z = row // WIDTH
                x = row - z * WIDTH
                if idx >= PLANE:
                    t = idx - PLANE
                    d = damp_vol[t]
                    cand = 15 if (sky and val == 15 and not d) else val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 0):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if idx < limit_y:
                    t = idx + PLANE
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 1):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z > 0:
                    t = idx - WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 2):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z < WIDTH - 1:
                    t = idx + WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 3):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x > 0:
                    t = idx - 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 4):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x < WIDTH - 1:
                    t = idx + 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 5):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)

    async def _flood(self, light, properties, shapes, work, *, sky=False, damp_vol=None):
        size = len(light)
        if damp_vol is None:
            damp_vol = properties.translate(_DAMP)
        queued, queue = self._seed_queue(light, properties, damp_vol, shapes, sky)
        await work.pause()
        if not queue:
            return
        popleft = queue.popleft
        append = queue.append
        limit_y = size - PLANE
        processed = 0
        if shapes is None:
            while queue:
                idx = popleft()
                queued[idx] = 0
                val = light[idx]
                row = idx % PLANE
                z = row // WIDTH
                x = row - z * WIDTH
                if idx >= PLANE:
                    t = idx - PLANE
                    d = damp_vol[t]
                    cand = 15 if (sky and val == 15 and not d) else val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if idx < limit_y:
                    t = idx + PLANE
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z > 0:
                    t = idx - WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z < WIDTH - 1:
                    t = idx + WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x > 0:
                    t = idx - 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x < WIDTH - 1:
                    t = idx + 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t]:
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                processed += 1
                if (processed & 1023) == 0:
                    await work.pause()
        else:
            occludes = self.data.occludes
            while queue:
                idx = popleft()
                queued[idx] = 0
                val = light[idx]
                sh_idx = shapes[idx]
                row = idx % PLANE
                z = row // WIDTH
                x = row - z * WIDTH
                if idx >= PLANE:
                    t = idx - PLANE
                    d = damp_vol[t]
                    cand = 15 if (sky and val == 15 and not d) else val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 0):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if idx < limit_y:
                    t = idx + PLANE
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 1):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z > 0:
                    t = idx - WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 2):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if z < WIDTH - 1:
                    t = idx + WIDTH
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 3):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x > 0:
                    t = idx - 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 4):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                if x < WIDTH - 1:
                    t = idx + 1
                    d = damp_vol[t]
                    cand = val - (d if d else 1)
                    if cand > light[t] and not occludes(sh_idx, shapes[t], 5):
                        light[t] = cand
                        if cand > 1 and not queued[t]:
                            queued[t] = 1
                            append(t)
                processed += 1
                if (processed & 1023) == 0:
                    await work.pause()

    @staticmethod
    def _packed_layer(volume, first_y):
        values = bytearray(4096)
        at = 0
        for y in range(first_y, first_y + 16):
            source = y * PLANE + 16 * WIDTH + 16
            for _ in range(16):
                values[at:at + 16] = volume[source:source + 16]
                source += WIDTH
                at += 16
        if values.count(0) == 4096:
            return None
        if values.count(15) == 4096:
            return FULL_LAYER
        return bytes(map(_or, values[::2], values[1::2].translate(_SHIFT4)))

    def solve_sync(self, chunks, encoder):
        """Synchronous bit-exact solve for off-thread worker pools."""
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
            properties = self._fill_sync(chunks, first, last, encoder.section_count)
            damp_vol = properties.translate(_DAMP)
            complex_shapes = any(any(value if isinstance(value, bytes) else (value,))
                for chunk in chunks for value in chunk.patterns[max(0, first - 1):min(encoder.section_count, last)])
            shapes = self._fill_sync(chunks, first, last, encoder.section_count, patterns=True) if complex_shapes else None
            skylight = None
            if encoder.has_skylight:
                initial = uniform[last + 1] if last + 1 < count else 15
                skylight = self._direct_sky_sync(properties, shapes, initial)
                self._flood_sync(skylight, properties, shapes, sky=True, damp_vol=damp_vol)
            emission = properties.translate(_EMISSION)
            blocklight = None
            if any(emission):
                blocklight = emission
                self._flood_sync(blocklight, properties, shapes, damp_vol=damp_vol)
            for layer in range(first, last + 1):
                sky[layer] = self._packed_layer(skylight, (layer - first) * 16) if skylight is not None else None
                block[layer] = self._packed_layer(blocklight, (layer - first) * 16) if blocklight is not None else None
        center = chunks[4]
        shared = band is None and (not encoder.has_skylight or all(value == 15 for value in uniform))
        wire = encoder.light_data if shared else encode_light(sky, block)
        return LitChunk(center.section_data, wire, center.heightmaps)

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
            damp_vol = properties.translate(_DAMP)
            await work.pause()
            complex_shapes = any(any(value if isinstance(value, bytes) else (value,))
                for chunk in chunks for value in chunk.patterns[max(0, first - 1):min(encoder.section_count, last)])
            shapes = await self._fill(chunks, first, last, encoder.section_count, work, patterns=True) if complex_shapes else None
            await work.pause()
            skylight = None
            if encoder.has_skylight:
                initial = uniform[last + 1] if last + 1 < count else 15
                skylight = await self._direct_sky(properties, shapes, initial, work)
                await self._flood(skylight, properties, shapes, work, sky=True, damp_vol=damp_vol)
            emission = properties.translate(_EMISSION)
            blocklight = None
            if any(emission):
                blocklight = emission
                await self._flood(blocklight, properties, shapes, work, damp_vol=damp_vol)
            for layer in range(first, last + 1):
                sky[layer] = self._packed_layer(skylight, (layer - first) * 16) if skylight is not None else None
                block[layer] = self._packed_layer(blocklight, (layer - first) * 16) if blocklight is not None else None
                await work.pause()
        center = chunks[4]
        shared = band is None and (not encoder.has_skylight or all(value == 15 for value in uniform))
        wire = encoder.light_data if shared else encode_light(sky, block)
        return LitChunk(center.section_data, wire, center.heightmaps)
