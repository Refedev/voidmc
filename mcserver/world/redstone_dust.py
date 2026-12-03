"""Native wire connections, attenuation and compact section-local work masks."""
from array import array
import struct
import sys


HORIZONTAL = ((0, -1), (0, 1), (-1, 0), (1, 0))


class DustData:
    def __init__(self, blocks, binary, conducting):
        self.block = blocks.by_name['redstone_wire']
        self.low, self.high = self.block.minimum, self.block.maximum
        self.conducting = conducting
        self.item, self.dot, self.cross, trait_count, unique_pages = struct.unpack_from('<5H', binary)
        self.palette = struct.unpack_from(f'<{trait_count}H', binary, 10)
        directory_start = 10 + trait_count * 2
        pages_start = directory_start + (len(blocks.state_blocks) + 31) // 32 * 2
        self.directory = array('H')
        self.directory.frombytes(binary[directory_start:pages_start])
        if sys.byteorder != 'little':
            self.directory.byteswap()
        codes_start = pages_start + unique_pages * 32
        self.pages = memoryview(binary)[pages_start:codes_start]
        self.codes = memoryview(binary)[codes_start:]
        schema = {name: (values, stride) for name, values, stride in self.block.schema}
        self.power_stride = schema['power'][1]
        self.side_offsets = []
        for name in ('north', 'south', 'west', 'east'):
            values, stride = schema[name]
            self.side_offsets.append(tuple((values.index(side) - values.index('none')) * stride
                                           for side in ('none', 'side', 'up')))
        self._signals = {}

    def contains(self, state):
        return self.low <= state <= self.high

    def traits(self, state):
        page = self.directory[state >> 5]
        return self.palette[self.pages[page * 32 + (state & 31)]]

    def power(self, state):
        return self.codes[state - self.low] >> 4 if self.contains(state) else 0

    def output_mask(self, state):
        if not self.contains(state):
            return 0
        code = self.codes[state - self.low]
        return (16 | (code & 15)) if code >= 16 else 0

    def with_power(self, state, level):
        return state + (level - self.power(state)) * self.power_stride

    def emitted(self, state):
        code = self.codes[state - self.low]
        signals = self._signals.get(code)
        if signals is None:
            level = code >> 4
            # A receiver looks toward the wire. UP therefore feeds the support below.
            levels = (0, level, *(level if code & (1 << (i ^ 1)) else 0 for i in range(4)))
            self._signals[code] = signals = (levels, levels)
        return signals

    def shape(self, read, position, state):
        x, y, z = position
        can_rise = not self.conducting(read((x, y + 1, z)))
        sides = [0, 0, 0, 0]
        for i, (dx, dz) in enumerate(HORIZONTAL):
            nx, nz = x + dx, z + dz
            neighbor = read((nx, y, nz))
            traits = self.traits(neighbor)
            if can_rise and traits & 2 and self.contains(read((nx, y + 1, nz))):
                sides[i] = 2 if traits & (1 << (6 + (i ^ 1))) else 1
            elif (traits & (1 << (2 + i))
                  or (not self.conducting(neighbor) and self.contains(read((nx, y - 1, nz))))):
                sides[i] = 1
        north_south, west_east = sides[0] or sides[1], sides[2] or sides[3]
        code = self.codes[state - self.low]
        result = self.dot + (code >> 4) * self.power_stride
        if not (north_south or west_east or code & 15):
            return result
        if not north_south:
            sides[2], sides[3] = sides[2] or 1, sides[3] or 1
        if not west_east:
            sides[0], sides[1] = sides[0] or 1, sides[1] or 1
        for offsets, side in zip(self.side_offsets, sides):
            result += offsets[side]
        return result

    def toggle(self, read, position, state):
        mask = self.codes[state - self.low] & 15
        if mask not in (0, 15):
            return state
        basis = self.cross if mask == 0 else self.dot
        return self.shape(read, position, self.with_power(basis, self.power(state)))

    def target(self, read, position, external):
        if external == 15:
            return 15
        x, y, z = position
        can_rise = not self.conducting(read((x, y + 1, z)))
        incoming = 0
        for dx, dz in HORIZONTAL:
            nx, nz = x + dx, z + dz
            neighbor = read((nx, y, nz))
            incoming = max(incoming, self.power(neighbor))
            if self.conducting(neighbor):
                if can_rise:
                    incoming = max(incoming, self.power(read((nx, y + 1, nz))))
            else:
                incoming = max(incoming, self.power(read((nx, y - 1, nz))))
        return max(external, incoming - 1)


class WireSections:
    """Membership and transient power/shape work stored as section bitsets."""

    def __init__(self, capacity):
        if type(capacity) is not int or not 1 <= capacity <= 16384:
            raise ValueError('max_wire_sections must be 1..16384')
        self.capacity = capacity
        self.members, self.pending, self.reshape = {}, {}, {}

    @staticmethod
    def key(world, position):
        x, y, z = position
        return world, x >> 4, y >> 4, z >> 4

    @staticmethod
    def bit(position):
        x, y, z = position
        return 1 << ((y & 15) << 8 | (z & 15) << 4 | x & 15)

    def mark(self, world, position, *, enroll=False, shape=False):
        key = self.key(world, position)
        members = self.members.get(key, 0)
        if not members and (not enroll or len(self.members) >= self.capacity):
            return False
        bit = self.bit(position)
        if not members & bit:
            if not enroll:
                return False
            self.members[key] = members | bit
            shape = True
        self.pending[key] = self.pending.get(key, 0) | bit
        if shape:
            self.reshape[key] = self.reshape.get(key, 0) | bit
        return True

    def forget(self, world, position):
        key = self.key(world, position)
        bit = self.bit(position)
        for mapping in (self.members, self.pending, self.reshape):
            remaining = mapping.get(key, 0) & ~bit
            if remaining:
                mapping[key] = remaining
            else:
                mapping.pop(key, None)

    def take(self):
        key = next(iter(self.pending))
        bits = self.pending.pop(key)
        shapes = self.reshape.pop(key, 0)
        _, cx, sy, cz = key
        batch = []
        # All reads are within two face steps (25 positions). 20 cells fit a 512-read transaction.
        while bits and len(batch) < 20:
            bit = bits & -bits
            bits ^= bit
            index = bit.bit_length() - 1
            pos = (cx * 16 + (index & 15), sy * 16 + (index >> 8), cz * 16 + (index >> 4 & 15))
            batch.append((pos, bool(shapes & bit)))
        if bits:
            self.pending[key] = bits
            if shapes & bits:
                self.reshape[key] = shapes & bits
        return key[0], batch

    def reset(self, world, chunk):
        for key, bits in self.members.items():
            if key[0] is world and (chunk is None or (abs(key[1]-chunk[0]) <= 1 and abs(key[3]-chunk[1]) <= 1)):
                self.pending[key] = bits
                self.reshape[key] = bits

    def remove_world(self, world):
        for key in tuple(self.members):
            if key[0] is world:
                self.members.pop(key)
                self.pending.pop(key, None)
                self.reshape.pop(key, None)
