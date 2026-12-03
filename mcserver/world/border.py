"""Small immutable records for square world borders and timed changes."""
from dataclasses import dataclass, field
from math import ceil, floor
from sys import float_info


MAX_BORDER_COORDINATE = 29_999_984
MAX_BORDER_DIAMETER = 2 * MAX_BORDER_COORDINATE
MAX_WARNING = (1 << 31) - 1
TICKS_PER_SECOND = 20
MAX_TRANSITION_TICKS = MAX_WARNING * TICKS_PER_SECOND
PLAYER_HALF_WIDTH = 0.30000001192092896  # Half of the native float player width.


def _finite_between(value, low, high):
    return type(value) in (int, float) and low <= value <= high


@dataclass(frozen=True, slots=True)
class WorldBorderSettings:
    center: tuple[float, float] = (0., 0.)
    diameter: float = MAX_BORDER_DIAMETER
    warning_blocks: int = 5
    warning_ticks: int = 300
    damage_buffer: float = 5.
    damage_per_block: float = .2

    def __post_init__(self):
        if (type(self.center) is not tuple or len(self.center) != 2 or
                not all(_finite_between(v, -MAX_BORDER_COORDINATE, MAX_BORDER_COORDINATE) for v in self.center)):
            raise ValueError('border center must be a finite (x, z) within the world limit')
        if not _finite_between(self.diameter, 1, MAX_BORDER_DIAMETER):
            raise ValueError('border diameter must be finite and within 1..59999968')
        for warning in (self.warning_blocks, self.warning_ticks):
            if type(warning) is not int or not 0 <= warning <= MAX_WARNING:
                raise ValueError('border warnings must be nonnegative VarInts')
        for damage in (self.damage_buffer, self.damage_per_block):
            if not _finite_between(damage, 0, float_info.max):
                raise ValueError('border damage settings must be finite and nonnegative')


@dataclass(frozen=True, slots=True)
class BorderState:
    settings: WorldBorderSettings
    start_diameter: float
    start_tick: int
    duration_ticks: int
    final_bounds: tuple[float, float, float, float] = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, 'final_bounds', self._bounds(self.settings.diameter))

    def remaining_ticks(self, tick):
        return min(self.duration_ticks, max(0, self.start_tick + self.duration_ticks - tick))

    def size_at(self, tick):
        remaining = self.remaining_ticks(tick)
        target = self.settings.diameter
        if not remaining:
            return target
        progress = (self.duration_ticks - remaining) / self.duration_ticks
        return self.start_diameter + (target - self.start_diameter) * progress

    def _bounds(self, diameter):
        x, z = self.settings.center
        radius = diameter / 2.
        limit = MAX_BORDER_COORDINATE
        return max(x - radius, -limit), min(x + radius, limit), max(z - radius, -limit), min(z + radius, limit)

    def bounds_at(self, tick):
        if not self.remaining_ticks(tick):
            return self.final_bounds
        # The server uses the previous tick's extent for geometry while lerping.
        return self._bounds(self.size_at(tick - 1))

    def first_damage_tick(self, tick, x, z):
        remaining = self.remaining_ticks(tick)
        target = self.settings.diameter
        if not remaining or target >= self.start_diameter:
            return None
        center_x, center_z = self.settings.center
        threshold = 2. * (max(abs(x - center_x), abs(z - center_z)) - self.settings.damage_buffer)
        if threshold <= target:
            return None
        fraction = (self.start_diameter - threshold) / (self.start_diameter - target)
        first = self.start_tick + floor(fraction * self.duration_ticks) + 2
        return max(tick + 1, min(self.start_tick + self.duration_ticks, first))


DEFAULT_BORDER = BorderState(WorldBorderSettings(), MAX_BORDER_DIAMETER, 0, 0)


def contains_block(bounds, position):
    x, _, z = position
    min_x, max_x, min_z, max_z = bounds
    return min_x <= x < max_x and min_z <= z < max_z


def clip_body(bounds, previous, target, half_width):
    min_x, max_x, min_z, max_z = bounds
    low_x, high_x = floor(min_x) + half_width, ceil(max_x) - half_width
    low_z, high_z = floor(min_z) + half_width, ceil(max_z) - half_width
    if low_x <= previous[0] <= high_x and low_z <= previous[2] <= high_z:
        x, y, z = target
        return max(low_x, min(high_x, x)), y, max(low_z, min(high_z, z))
    return target


def distance_to_border(bounds, x, z):
    min_x, max_x, min_z, max_z = bounds
    return min(x - min_x, max_x - x, z - min_z, max_z - z)
