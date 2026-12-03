"""Java 26.1 directional redstone rules and shared comparator arithmetic."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from ..modules.block_rules import DIRECTION
from .experience import f32


@dataclass(frozen=True, slots=True)
class DiodeState:
    facing: int
    delay: int
    powered: bool
    locked: bool
    subtract: bool
    comparator: bool


class DiodeData:
    def __init__(self, blocks):
        root = Path(__file__).parents[1] / 'data'
        native = json.loads((root / 'diode_analog.json').read_bytes())
        self.analog = dict(native['analog'])
        self.sound = native['click_sound']
        self.states = {}
        self.block_entities = {}
        for name in ('repeater', 'comparator'):
            block = blocks.by_name[name]
            comparator = name == 'comparator'
            for state in range(block.minimum, block.maximum + 1):
                props = block.properties(state)
                self.states[state] = DiodeState(DIRECTION[props['facing']], 2 * props.get('delay', 1),
                                                props['powered'], props.get('locked', False),
                                                props.get('mode') == 'subtract', comparator)
                if comparator:
                    self.block_entities[state] = native['entity']


@lru_cache(maxsize=60)
def directional_signal(facing, level):
    values = tuple(level if side == facing else 0 for side in range(6))
    return values, values


def comparison(rear, side, subtract):
    if subtract:
        return max(0, rear - side)
    return rear if rear >= side else 0


def container_signal(slots, size, stack_limits):
    fullness = 0.
    for stack in slots:
        if stack is not None:
            fullness = f32(fullness + f32(stack.count / stack_limits[stack.item_id]))
    return math.floor(f32(f32(fullness / size) * 14)) + 1 if fullness else 0


@lru_cache(maxsize=1)
def _rigid_support():
    return (Path(__file__).parents[1] / 'data/diode_support.bin').read_bytes()


def supports_diode(state):
    return bool(_rigid_support()[state >> 3] & (1 << (state & 7)))
