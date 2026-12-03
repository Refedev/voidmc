"""Native lightning lifecycle and compact block tables."""
from array import array
from bisect import bisect_left
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys

from .blocks import MAX_STATE


_DATA = Path(__file__).parents[1] / 'data'
_SKIP_DENOMINATOR = math.log1p(-1 / 100_000)


def storm_sample(tick, offset, slots, draw):
    """Jump over failed independent 1-in-100,000 trials in tick order."""
    skipped = math.floor(math.log1p(-draw) / _SKIP_DENOMINATOR)
    elapsed, slot = divmod(offset + skipped, slots)
    return tick + elapsed, slot


@dataclass(slots=True)
class BoltLife:
    flashes: int
    life: int = 2

    def advance(self, random):
        """Return (repeat ignition, discard) for one native bolt tick."""
        self.life -= 1
        if self.life >= 0:
            return False, False
        if self.flashes == 0:
            return False, True
        if self.life < -random.randrange(10):
            self.flashes -= 1
            self.life = 1
            random.getrandbits(64)  # The native flash also draws a seed; each client renders locally.
            return True, False
        return False, False


def _load(name):
    result = json.loads((_DATA / name).read_bytes())
    if (result['minecraft'], result['protocol']) != ('26.1', 775):
        raise ValueError('Lightning data does not match target protocol')
    return result


@dataclass(frozen=True, slots=True)
class RodData:
    radius: int
    ticks: int
    event: int
    states: dict


@lru_cache(maxsize=1)
def rod_data():
    data = _load('lightning_rods.json')
    return RodData(data['range'], data['ticks'], data['effect'],
                   {int(state): tuple(row) for state, row in data['states'].items()})


class LightningData:
    __slots__ = ('entity', 'tracking_blocks', '_fire', '_copper', '_count')

    def __init__(self):
        data = _load('lightning.json')
        self.entity = data['entity']
        self.tracking_blocks = data['tracking_chunks'] * 16
        self._fire = (_DATA / 'lightning_fire.bin').read_bytes()
        copper = (_DATA / 'lightning_copper.bin').read_bytes()
        if (len(self._fire) != (MAX_STATE + 4) // 4 or len(copper) % 6
                or hashlib.sha256(self._fire).hexdigest() != data['fire_sha256']
                or hashlib.sha256(copper).hexdigest() != data['copper_sha256']):
            raise ValueError('Lightning block table identity mismatch')
        self._copper = array('H')
        self._copper.frombytes(copper)
        if sys.byteorder != 'little':
            self._copper.byteswap()
        self._count = len(copper) // 6

    def fire_flags(self, state):
        return (self._fire[state >> 2] >> (2 * (state & 3))) & 3

    def copper(self, state):
        values, count = self._copper, self._count
        index = bisect_left(values, state, 0, count)
        if index == count or values[index] != state:
            return None
        return values[count + index], values[2*count + index]


@lru_cache(maxsize=1)
def lightning_data():
    return LightningData()
