"""Java 26.1 item frame geometry and packed placement support flags."""
from functools import lru_cache
import json
from pathlib import Path

from ..interaction_data import interaction_data
from ..protocol.packets.entities import angle_byte


class FrameData:
    def __init__(self):
        folder = Path(__file__).parents[1] / 'data'
        raw = json.loads((folder / 'item_frames.json').read_bytes())
        self.blocks = interaction_data()
        self.support = (folder / 'item_frame_support.bin').read_bytes()
        if raw['state_count'] != len(self.blocks.state_blocks):
            raise ValueError('frame placement support must match the active block registry')
        self.types = tuple(tuple(variant) for variant in raw['types'])
        self.items = {item: bool(index) for index, (_, item) in enumerate(self.types)}
        self.angles = tuple(tuple(map(angle_byte, row)) for row in raw['angles'])
        self.offsets = tuple(tuple(tuple(box) for box in row) for row in raw['offsets'])
        self.centers = tuple(tuple((box[axis] + box[axis + 3]) / 2 for axis in range(3))
                             for box, _ in self.offsets)
        self.rotations = raw['rotations']
        self.item_key, self.item_kind, self.rotation_key, self.rotation_kind = raw['metadata']
        self.direction_key, self.direction_kind = raw['direction']

    def supported(self, state, facing):
        flags = self.support[state >> 2] >> ((state & 3) << 1) & 3
        return bool(flags & (3 if facing >= 2 else 1))

    def box(self, cell, face, mapped=False):
        return tuple(value + cell[axis % 3] for axis, value in enumerate(self.offsets[face][mapped]))

    @staticmethod
    def analog(stack, rotation):
        return rotation + 1 if stack is not None else 0


@lru_cache(maxsize=1)
def frame_data():
    return FrameData()
