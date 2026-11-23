"""Rules for one random block tick and sparse indexes over chunk sections."""
from functools import lru_cache
import json
from pathlib import Path
from struct import iter_unpack

from ..modules.block_rules import BlockInteractionRules, BlockPlan, _Context
from ..protocol.buffer import PacketReader, ProtocolError
from .blocks import AIR_STATES
from .experience import f32

FARMLAND, CANE, CROP, BEETROOT, WART, STEM = range(1, 7)
_FULL_SECTION = (1 << 4096) - 1


class GrowthRules:
    def __init__(self, data):
        self.blocks = BlockInteractionRules()
        self.soil_supporters = frozenset(data['maintains_farmland'])
        self.default_speed = data['random_tick_speed']
        flags = bytearray(len(self.blocks.data.state_blocks))
        groups = {
            FARMLAND: ('farmland',), CANE: ('sugar_cane',),
            CROP: ('wheat', 'carrots', 'potatoes'), BEETROOT: ('beetroots',),
            WART: ('nether_wart',), STEM: ('pumpkin_stem', 'melon_stem'),
        }
        for group, names in groups.items():
            for name in names:
                block = self.blocks.data.by_name[name]
                last = block.maximum if group in (FARMLAND, CANE, STEM) else block.maximum - 1
                flags[block.minimum:last+1] = bytes((group,)) * (last-block.minimum+1)
        self.flags = bytes(flags)

    def plan(self, instance, position, rng, *, light=15, rain=False):
        ctx = _Context(instance)
        state = ctx.read(position)
        group = self.flags[state]
        block = self.blocks.data.block(state)
        plan = BlockPlan(ctx, 'growth', (position,))
        if group == FARMLAND:
            moisture = block.properties(state)['moisture']
            if rain or self._water_near(ctx, position):
                ctx.put(position, block.state(state, moisture=7))
            elif moisture:
                ctx.put(position, block.state(state, moisture=moisture-1))
            else:
                x, y, z = position
                if self.blocks.data.block(ctx.read((x,y+1,z))).name not in self.soil_supporters:
                    ctx.put(position, self.blocks.data.by_name['dirt'].default)
                    return self.blocks.finish(plan)
        elif group == CANE:
            x, y, z = position
            above = (x,y+1,z)
            if not ctx.inside(above) or ctx.read(above) not in AIR_STATES:
                return plan
            if self.flags[ctx.read((x,y-1,z))] == self.flags[ctx.read((x,y-2,z))] == CANE:
                return plan
            age = block.properties(state)['age']
            if age == 15:
                ctx.put(position, block.default)
                ctx.put(above, block.default)
                return self.blocks.finish(plan)
            ctx.put(position, block.state(state, age=age+1))
        elif group == WART:
            if rng.randrange(10) == 0:
                ctx.put(position, block.state(state, age=block.properties(state)['age']+1))
        elif group in (CROP, BEETROOT, STEM):
            if (group == BEETROOT and rng.randrange(3) == 0) or light < 9:
                return plan
            age = block.properties(state)['age']
            if group == STEM and age == 7:
                self.blocks.crops._fruit(ctx, position, block.name, rng)
                return self.blocks.finish(plan)
            speed = self.blocks.crops.growth_speed(ctx.read, position, block.name)
            if rng.randrange(int(f32(25./speed))+1) == 0:
                ctx.put(position, block.state(state, age=age+1))
        return plan

    def _water_near(self, ctx, position):
        x, y, z = position
        for py in (y,y+1):
            for pz in range(z-4,z+5):
                for px in range(x-4,x+5):
                    if self.blocks.water_fluid(ctx.read((px,py,pz))):
                        return True
        return False


@lru_cache(maxsize=1)
def growth_rules():
    path = Path(__file__).parents[1]/'data/random_growth.json'
    return GrowthRules(json.loads(path.read_bytes()))


def _slice(reader, length):
    end = reader.pos + length
    if end > len(reader.data):
        raise ProtocolError('incomplete chunk palette')
    start = reader.pos
    reader.pos = end
    return start, end


def _candidates(reader, flags):
    bits = reader.read_ubyte()
    if not bits:
        state = reader.read_varint()
        if not 0 <= state < len(flags):
            raise ProtocolError('invalid single block state')
        return _FULL_SECTION if flags[state] else 0
    if not (4 <= bits <= 8 or bits == 15):
        raise ProtocolError('invalid block palette width')
    if bits <= 8:
        count = reader.read_varint()
        if not 1 <= count <= 1 << bits:
            raise ProtocolError('invalid block palette length')
        palette = [reader.read_varint() for _ in range(count)]
        if any(not 0 <= state < len(flags) for state in palette):
            raise ProtocolError('invalid block state')
        table = bytes(flags[state] for state in palette)
    else:
        table = flags
    per_word = 64 // bits
    start, end = _slice(reader, (4096+per_word-1)//per_word*8)
    if bits <= 8 and not any(table):
        return 0
    mask = bytearray(512)
    entry_mask = (1 << bits)-1
    for start_index, (word,) in enumerate(iter_unpack('>Q', memoryview(reader.data)[start:end])):
        index = start_index * per_word
        if not word and not table[0]:
            continue
        for cell in range(index, min(index+per_word,4096)):
            entry = word & entry_mask
            if entry >= len(table):
                raise ProtocolError('block palette index outside its table')
            if table[entry]:
                mask[cell >> 3] |= 1 << (cell & 7)
            word >>= bits
    return int.from_bytes(mask, 'little')


def section_masks(encoder, sections, flags):
    """Read crop masks directly from the prepared wire bytes, without decoding a chunk."""
    if sections == encoder.empty_data:
        return
    reader = PacketReader(sections)
    for index in range(encoder.section_count):
        _slice(reader, 4)  # non-air and fluid counts (both shorts)
        mask = _candidates(reader, flags)
        bits = reader.read_ubyte()
        if not bits:
            reader.read_varint()
        else:
            if not (1 <= bits <= 3 or bits == encoder.biome_bits):
                raise ProtocolError('invalid biome palette width')
            if bits <= 3:
                length = reader.read_varint()
                if not 1 <= length <= 1 << bits:
                    raise ProtocolError('invalid biome palette length')
                for _ in range(length):
                    reader.read_varint()
            per_word = 64 // bits
            _slice(reader, (64+per_word-1)//per_word*8)
        yield index, mask
    if reader.remaining():
        raise ProtocolError('unexpected bytes after chunk sections')


def mask_position(mask, rank):
    """Find the rank-th marked position, using at most 12 bit-count steps."""
    start, width = 0, 4096
    while width > 1:
        width //= 2
        lower = mask & ((1 << width)-1)
        count = lower.bit_count()
        if rank < count:
            mask = lower
        else:
            mask >>= width
            start += width
            rank -= count
    return start
