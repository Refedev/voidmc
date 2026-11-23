"""A square client view described by three integers, not a coordinate set."""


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

    def update(self, cx, cz, radius):
        if radius < 0:
            raise ValueError("radius cannot be negative")
        old, old_radius = self.center, self.radius
        new = (cx, cz)
        if old == new and old_radius == radius:
            return [], []
        to_load = [(x, z) for x in range(cx - radius, cx + radius + 1)
                   for z in range(cz - radius, cz + radius + 1)
                   if not self._inside(x, z, old, old_radius)]
        to_load.sort(key=lambda c: self.order_key(c[0], c[1], new, radius))
        to_unload = [] if old is None else [
            (x, z) for x in range(old[0] - old_radius, old[0] + old_radius + 1)
            for z in range(old[1] - old_radius, old[1] + old_radius + 1)
            if not self._inside(x, z, new, radius)]
        self.center, self.radius = new, radius
        return to_load, to_unload
