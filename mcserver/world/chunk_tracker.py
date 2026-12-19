"""A square client view described by three integers, not a coordinate set."""


from array import array
from functools import lru_cache


@lru_cache(maxsize=8)
def _radial_indices(radius, ahead_x=0, ahead_z=0):
    """Shared two-byte offsets. Stable ties follow increasing x then z."""
    side = radius * 2 + 1
    def distance(index):
        x, z = divmod(index, side)
        dx, dz = x - radius, z - radius
        if not dx and not dz:
            return -1
        return (dx - ahead_x)**2 + (dz - ahead_z)**2
    return array('H', sorted(range(side * side), key=distance))


class AckMask:
    """One bit per position, only needed during an interrupted transition."""
    __slots__ = ('left', 'top', 'side', 'bits')

    def __init__(self, center, radius):
        self.left, self.top = center[0] - radius, center[1] - radius
        self.side = radius * 2 + 1
        self.bits = bytearray((self.side * self.side + 7) // 8)

    def contains(self, x, z):
        dx, dz = x - self.left, z - self.top
        if not (0 <= dx < self.side and 0 <= dz < self.side):
            return False
        i = dx * self.side + dz
        return bool(self.bits[i >> 3] & (1 << (i & 7)))

    def add(self, x, z):
        i = (x - self.left) * self.side + z - self.top
        self.bits[i >> 3] |= 1 << (i & 7)


class ChunkTracker:
    __slots__ = ("center", "radius")

    def __init__(self) -> None:
        self.center: tuple[int, int] | None = None
        self.radius = 0

    @staticmethod
    def _inside(x, z, center, radius):
        return center is not None and abs(x - center[0]) <= radius and abs(z - center[1]) <= radius

    @staticmethod
    def order_key(x, z, center, radius):
        """Radial load order with x/z tie breaks; no coordinate lookup table."""
        dx, dz = x - center[0], z - center[1]
        side = 2 * radius + 1
        return (dx*dx + dz*dz)*side*side + (dx + radius)*side + dz + radius

    @property
    def loaded_count(self) -> int:
        return (2 * self.radius + 1) ** 2 if self.center is not None else 0

    def plan(self, cx, cz, radius, partial=None, *, anticipate=False):
        """Stream the delta without materializing the entire view per player."""
        if radius < 0:
            raise ValueError("radius cannot be negative")
        old, old_radius = self.center, self.radius
        new = (cx, cz)
        if old == new and old_radius == radius and partial is None:
            return iter(()), iter(())
        self.center, self.radius = new, radius

        def loads():
            side = radius * 2 + 1
            # A non-radial order requires explicit acknowledgement bits.
            # Keep the current cell first and bias the rest one cell ahead
            # only for overlapping, unfinished moves, never a distant jump.
            ax = az = 0
            if anticipate and partial is not None and self._inside(cx, cz, old, radius):
                ax = (cx > old[0]) - (cx < old[0])
                az = (cz > old[1]) - (cz < old[1])
            # The server caps view distance at 32. Keep update() usable by
            # applications with custom, larger trackers too.
            indices = (_radial_indices(radius, ax, az) if radius <= 32 else
                       sorted(range(side * side), key=lambda i: (i // side - radius)**2 + (i % side - radius)**2))
            for index in indices:
                dx, dz = divmod(index, side)
                x, z = cx - radius + dx, cz - radius + dz
                if not (partial.contains(x, z) if partial else self._inside(x, z, old, old_radius)):
                    yield x, z

        def unloads():
            if old is None:
                return
            for x in range(old[0] - old_radius, old[0] + old_radius + 1):
                for z in range(old[1] - old_radius, old[1] + old_radius + 1):
                    if not self._inside(x, z, new, radius) and (partial is None or partial.contains(x, z)):
                        yield x, z
        return loads(), unloads()

    def update(self, cx, cz, radius):
        loads, unloads = self.plan(cx, cz, radius)
        return list(loads), list(unloads)
