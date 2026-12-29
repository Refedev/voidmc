"""Bounded, synchronous geometry for Java 26.1 obsidian portals."""
from dataclasses import dataclass

from ..interaction_data import interaction_data


MIN_WIDTH, MIN_HEIGHT, MAX_SIZE = 2, 3, 21
FRAME_CHANGES = MAX_SIZE ** 2
FRAME_DEPENDENCIES = FRAME_CHANGES + 4 * MAX_SIZE


@dataclass(frozen=True, slots=True)
class PortalFrame:
    base: tuple[int, int, int]
    axis: str
    width: int
    height: int

    def cell(self, along, up, across=0):
        x, y, z = self.base
        if self.axis == 'x':
            return x + along, y + up, z + across
        return x + across, y + up, z + along

    def offsets(self, position):
        x, y, z = (value - base for value, base in zip(position, self.base))
        return (x, y, z) if self.axis == 'x' else (z, y, x)

    def interior(self):
        for up in range(self.height):
            for along in range(self.width):
                yield self.cell(along, up)

    def outline(self):
        for along in range(self.width):
            yield self.cell(along, -1)
            yield self.cell(along, self.height)
        for up in range(self.height):
            yield self.cell(-1, up)
            yield self.cell(self.width, up)

    def chunks(self):
        x0, _, z0 = self.cell(-1, 0, -1)
        x1, _, z1 = self.cell(self.width, 0, 1)
        for cx in range(x0 // 16, x1 // 16 + 1):
            for cz in range(z0 // 16, z1 // 16 + 1):
                yield cx, cz

    def touches(self, position, width=.6, height=1.8):
        along, up, across = self.offsets(position)
        radius = width / 2
        return (-radius < along < self.width + radius and -height < up < self.height
                and -radius < across < 1 + radius)

    def arrival(self, destination, position, rotation, width=.6, height=1.8):
        if width > destination.width or height > destination.height:
            return None
        along, up, across = self.offsets(position)
        radius = width / 2
        horizontal = clamp((along-radius)/(self.width-width), 0., 1.) if width < self.width else .5
        vertical = clamp(up/(self.height-height), 0., 1.) if height < self.height else 0.
        along = radius + horizontal * (destination.width-width)
        up = vertical * (destination.height-height)
        # Wider bodies straddle the plane and require clearance on both sides.
        across = clamp(across, radius, 1.-radius) if width < 1. else .5
        yaw, pitch = rotation
        return destination.cell(along, up, across), (yaw + 90. if self.axis != destination.axis else yaw, pitch)


def clamp(value, low, high):
    return max(low, min(high, value))


class PortalGeometry:
    __slots__ = ('obsidian', 'states', 'empty', 'air')

    def __init__(self):
        blocks = interaction_data().by_name
        self.obsidian = blocks['obsidian'].default
        self.states = {axis: blocks['nether_portal'].state(axis=axis) for axis in ('x', 'z')}
        self.air = frozenset(blocks[name].default for name in ('air', 'cave_air', 'void_air'))
        self.empty = self.air.union(self.states.values(), *(range(blocks[name].minimum, blocks[name].maximum + 1)
                                    for name in ('fire', 'soul_fire')))

    def find(self, world, position, axis):
        encoder = world.encoder

        def read(pos):
            x, y, z = pos
            if encoder.min_y <= y < encoder.min_y + encoder.height and abs(x) < 30_000_000 and abs(z) < 30_000_000:
                return world.get_block(*pos)
            return None

        if read(position) not in self.empty:
            return None
        start = PortalFrame(position, axis, 0, 0)
        down = 0
        while down > -MAX_SIZE and read(start.cell(0, down - 1)) in self.empty:
            down -= 1
        if read(start.cell(0, down - 1)) != self.obsidian:
            return None

        def side(direction):
            for distance in range(1, MAX_SIZE + 1):
                offset = direction * distance
                state = read(start.cell(offset, down))
                if state == self.obsidian:
                    return offset
                if state not in self.empty or read(start.cell(offset, down - 1)) != self.obsidian:
                    break
            return None

        left, right = side(-1), side(1)
        if left is None or right is None or not MIN_WIDTH <= right - left - 1 <= MAX_SIZE:
            return None
        row = PortalFrame(start.cell(left + 1, down), axis, right - left - 1, 0)
        for height in range(1, MAX_SIZE + 1):
            states = [read(row.cell(along, height)) for along in range(row.width)]
            if all(state == self.obsidian for state in states):
                return PortalFrame(row.base, axis, row.width, height) if height >= MIN_HEIGHT else None
            if (any(state not in self.empty for state in states)
                    or read(row.cell(-1, height)) != self.obsidian or read(row.cell(row.width, height)) != self.obsidian):
                break
        return None

    def intact(self, world, frame):
        return (all(world.get_block(*pos) == self.obsidian for pos in frame.outline())
                and all(world.get_block(*pos) == self.states[frame.axis] for pos in frame.interior()))

    def ignition(self, world, position, axis=None):
        for direction in ('x', 'z') if axis is None else (axis,):
            frame = self.find(world, position, direction)
            if frame is None:
                continue
            expected = {pos: world.get_block(*pos) for pos in (*frame.outline(), *frame.interior())}
            if all(expected[pos] == self.obsidian for pos in frame.outline()) and all(
                expected[pos] in self.empty for pos in frame.interior()
            ):
                state = self.states[direction]
                return frame, expected, {pos: state for pos in frame.interior() if expected[pos] != state}
        return None
