"""Java 26.1 weather levels and float32 tick ramps."""
from dataclasses import dataclass
from functools import lru_cache
import struct


TICKS_PER_SECOND = 20
RAIN_RANGES = ((12_000, 180_000), (12_000, 24_000))
THUNDER_RANGES = ((12_000, 180_000), (3_600, 15_600))


def _float32(value):
    return struct.unpack('>f', struct.pack('>f', value))[0]


_SPEED = _float32(.01)


@dataclass(frozen=True, slots=True)
class WeatherSnapshot:
    rain: float = 0.
    thunder: float = 0.

    @property
    def raining(self):
        return self.rain > .2

    @property
    def thundering(self):
        return _float32(self.rain * self.thunder) > .9


CLEAR_WEATHER = WeatherSnapshot()


def _steps(level, target):
    values = [level]
    delta = _SPEED if target else -_SPEED
    while level != target:
        level = min(1., max(0., _float32(level + delta)))
        values.append(level)
    return tuple(values)


@lru_cache(maxsize=2)
def _from_endpoint(level):
    return _steps(level, 1. - level)


@dataclass(frozen=True, slots=True)
class WeatherRamp:
    start: int
    values: tuple[float, ...]

    @property
    def end(self):
        return self.start + len(self.values) - 1

    @property
    def target(self):
        return self.values[-1]

    def at(self, tick):
        return self.values[min(len(self.values) - 1, max(0, tick - self.start))]


def transition(level, target, tick):
    """Keep endpoints scalar and reuse the common uninterrupted ramps."""
    if target not in (0., 1.) or not 0. <= level <= 1.:
        raise ValueError('invalid weather ramp endpoints')
    if target == level:
        return target
    values = _from_endpoint(level) if level in (0., 1.) else _steps(level, target)
    return WeatherRamp(tick, values)
