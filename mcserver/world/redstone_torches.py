"""Native redstone torch states and shared packed support shapes."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from ..interaction_data import interaction_data
from ..modules.block_rules import DIRECTION, FACES, offset


TORCH_NAMES = ('redstone_torch', 'redstone_wall_torch')


@dataclass(frozen=True, slots=True)
class TorchState:
    lit: bool
    support: int
    toggled: int


class TorchData:
    def __init__(self, blocks):
        folder = Path(__file__).parents[1] / 'data'
        raw = json.loads((folder / 'redstone_torches.json').read_bytes())
        self.delay = raw['delay']
        self.window = raw['window']
        self.maximum = raw['maximum']
        self.restart = raw['restart']
        self.burnout_event = raw['burnout_event']
        self._support = (folder / 'redstone_torch_support.bin').read_bytes()
        self._shift = raw['support_page_bits']
        self._mask = (1 << self._shift) - 1
        self._pages = (len(blocks.state_blocks) + self._mask) >> self._shift

        self.states, self.signals = {}, {}
        strong = (15, 0, 0, 0, 0, 0)
        for name in TORCH_NAMES:
            block = blocks.by_name[name]
            for state in range(block.minimum, block.maximum + 1):
                properties = block.properties(state)
                support = DIRECTION[properties['facing']] ^ 1 if 'facing' in properties else 0
                lit = properties['lit']
                self.states[state] = TorchState(lit, support, block.state(state, lit=not lit))
                if lit:
                    weak = tuple(0 if face == (support ^ 1) else 15 for face in range(6))
                    self.signals[state] = weak, strong

    def support_mask(self, state):
        page = self._support[state >> self._shift]
        return self._support[self._pages + (page << self._shift) + (state & self._mask)]

    def supported_by(self, state, support):
        return bool(self.support_mask(state) & (1 << (support ^ 1)))

    def supported(self, read, position, state):
        support = self.states[state].support
        return self.supported_by(read(offset(position, FACES[support])), support)


@lru_cache(maxsize=1)
def torch_data():
    return TorchData(interaction_data())
