"""Bounded piston motion over integer block states."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from ..interaction_data import interaction_data
from ..modules.block_rules import DIRECTION, FACES, NAMES, offset
from ..protocol.nbt import Byte, Compound, Float, String, encode_network_nbt


AIR, MOVE, DESTROY, PUSH_ONLY, BLOCK = range(5)
BASE_NAMES = ('piston', 'sticky_piston')


@dataclass(frozen=True, slots=True)
class PistonState:
    state: int
    facing: int
    sticky: bool
    extended: bool
    toggled: int
    head: int
    short_head: int
    moving: int
    cargo: int
    block_id: int


class PistonData:
    def __init__(self, blocks):
        path = Path(__file__).parents[1] / 'data'
        raw = json.loads((path / 'pistons.json').read_bytes())
        self.reactions = (path / 'piston_reactions.bin').read_bytes()
        if raw['state_count'] != len(blocks.state_blocks):
            raise ValueError('piston states must match the active protocol')
        self.pages = (raw['state_count'] + 31) >> 5
        self.maximum = raw['max_push']
        self.motion_ticks = raw['motion_ticks']
        self.push_offset = raw['push_offset']
        self.push_limit = raw['push_limit']
        self.extend, self.contract, self.drop = raw['actions']
        self.entity_type = raw['tile_type']
        self.blocks = blocks
        head, moving = (blocks.by_name[name] for name in ('piston_head', 'moving_piston'))
        self.heads = range(head.minimum, head.maximum + 1)
        self.moving = range(moving.minimum, moving.maximum + 1)
        self.bases = {}
        for sticky, name in enumerate(BASE_NAMES):
            base = blocks.by_name[name]
            kind = 'sticky' if sticky else 'normal'
            for state in range(base.minimum, base.maximum + 1):
                props = base.properties(state)
                facing, extended = props['facing'], props['extended']
                self.bases[state] = PistonState(
                    state, DIRECTION[facing], bool(sticky), extended, base.state(state, extended=not extended),
                    head.state(head.default, facing=facing, type=kind, short=False),
                    head.state(head.default, facing=facing, type=kind, short=True),
                    moving.state(moving.default, facing=facing, type=kind),
                    moving.state(moving.default, facing=facing, type='normal'),
                    blocks.state_blocks[state],
                )
        self.slime = blocks.by_name['slime_block'].default
        self.honey = blocks.by_name['honey_block'].default
        self.sticky = {self.slime, self.honey}

    def reaction(self, state):
        page = self.reactions[state >> 5]
        packed = self.reactions[self.pages + (page << 4) + ((state & 31) >> 1)]
        return packed >> ((state & 1) << 2) & 15

    def is_device(self, state):
        return state in self.bases or state in self.heads or state in self.moving

    def dry(self, state):
        block = self.blocks.block(state)
        if block.has('waterlogged'):
            return block.state(state, waterlogged=False)
        return state

    def tile_tag(self, state, facing, progress, extending, source):
        block = self.blocks.block(state)
        values = {'Name': String('minecraft:' + block.name)}
        properties = block.properties(state)
        if properties:
            values['Properties'] = Compound({
                key: String(str(value).lower() if type(value) is bool else str(value))
                for key, value in properties.items()
            })
        return encode_network_nbt(Compound({
            'blockState': Compound(values),
            'facing': Byte(facing),
            'progress': Float(progress),
            'source': Byte(int(source)),
            'extending': Byte(int(extending)),
        }))

    def resolve(self, read, inside, base, facing, extending):
        """Return moved states and broken states after testing all dependencies."""
        travel = facing if extending else facing ^ 1
        forward = FACES[travel]
        front = offset(base, FACES[facing])
        start = front if extending else offset(front, FACES[facing])

        def state_at(position):
            if not extending and position == front:
                return 0
            return read(position)

        state = state_at(start)
        first = self.reaction(state)
        if not inside(start):
            return None
        if first == AIR:
            return {}, {}
        if first == DESTROY and extending:
            return {}, {start: state}
        if first not in (MOVE, PUSH_ONLY) or first == PUSH_ONLY and not extending:
            return None

        moves, breaks = {}, {}
        pending = [(start, state)]
        while pending:
            position, state = pending.pop()
            if position in moves:
                continue
            if len(moves) == self.maximum:
                return None
            moves[position] = state
            target = offset(position, forward)
            if target == base or not inside(target):
                return None
            ahead = state_at(target)
            reaction = self.reaction(ahead)
            if reaction == BLOCK:
                return None
            if reaction == DESTROY:
                breaks[target] = ahead
            elif reaction != AIR:
                pending.append((target, ahead))
            if state not in self.sticky:
                continue
            for face, step in enumerate(FACES):
                if face == travel:
                    continue
                attached = offset(position, step)
                if attached == base or attached in moves or not inside(attached):
                    continue
                other = state_at(attached)
                if self.reaction(other) == MOVE and (other not in self.sticky or other == state):
                    pending.append((attached, other))
        return moves, breaks


@lru_cache(maxsize=1)
def piston_data():
    return PistonData(interaction_data())
