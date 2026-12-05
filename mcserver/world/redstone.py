"""Shared native switch states and local weak/direct signal rules."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from ..interaction_data import interaction_data
from ..modules.block_rules import DIRECTION, FACES, offset, relative
from .experience import f32
from .lightning import rod_data
from .redstone_diodes import DiodeData, directional_signal
from .redstone_dust import DustData
from .redstone_torches import torch_data


_ZERO = (0,) * 6
NO_SIGNAL = (_ZERO, _ZERO)
LEVER, BUTTON, PLATE = 'lever', 'button', 'plate'


@dataclass(frozen=True, slots=True)
class Control:
    kind: str
    ticks: int
    arrows: bool = False
    living_only: bool = False
    max_weight: int = 0
    states: tuple = ()
    sounds: tuple = ()

    @property
    def sensor(self):
        return self.arrows or self.kind == PLATE


class RedstoneData:
    def __init__(self, raw, conductors, plate_support, blocks, dust_binary):
        self.blocks = blocks
        self.conductors = conductors
        self.plate_support = plate_support
        trapped = blocks.by_name['trapped_chest']
        self.trapped_range = range(trapped.minimum, trapped.maximum + 1)
        self.trapped_signals = tuple(((level,) * 6, (0, level, 0, 0, 0, 0)) for level in range(16))
        self.dust = DustData(blocks, dust_binary, self.conducting)
        self.lamp_off, self.lamp_on = raw['lamp']
        self.lamp_delay = raw['lamp_off_ticks'] / 20
        self.touch_box = tuple(raw['touch_box'])
        self.lever_sound = raw['lever_sound']
        self.controls, self.signals, self.shapes = {}, {}, {}
        self.torches = torch_data()
        self.signals.update(self.torches.signals)
        state_blocks = blocks.state_blocks
        self.receivers = {state_blocks[self.lamp_off]: 'lamp', state_blocks[blocks.by_name['hopper'].default]: 'hopper'}
        self.diodes = DiodeData(blocks)
        for name in ('repeater', 'comparator'):
            self.receivers[state_blocks[blocks.by_name[name].default]] = name
        self.signals.update({state: directional_signal(diode.facing, 15) for state, diode in self.diodes.states.items()
                             if not diode.comparator and diode.powered})
        shape_cache, signal_cache = {}, {}
        for row in raw['controls']:
            kind = {'LeverBlock': LEVER, 'ButtonBlock': BUTTON}.get(row['type'], PLATE)
            states = tuple(state for _, state in sorted((weak[0], state) for state, weak, *_ in row['states'])) if kind == PLATE else ()
            control = Control(kind, row.get('ticks', 0), row.get('arrows', False),
                              row.get('sensitivity') == 'MOBS', row.get('max_weight', 0),
                              states, tuple(row.get('sounds', ())))
            block = blocks.by_name[row['name'].removeprefix('minecraft:')]
            self.controls[state_blocks[block.default]] = control
            for state, weak, strong, *shape in row['states']:
                if any(weak) or any(strong):
                    signal = tuple(weak), tuple(strong)
                    self.signals[state] = signal_cache.setdefault(signal, signal)
                if shape and control.arrows:
                    box = tuple(shape[0])
                    self.shapes[state] = shape_cache.setdefault(box, box)
        state, weak, strong = raw['power_block']
        self.power_block = state
        self.signals[state] = (tuple(weak), tuple(strong))
        self.rods = rod_data().states
        rod_signals = tuple(((15,) * 6, tuple(15 if i == face else 0 for i in range(6))) for face in range(6))
        for state, (_, _, _, face) in self.rods.items():
            if face >= 0:
                self.signals[state] = rod_signals[face]
        for key, kind in raw['receivers'].items():
            block = blocks.by_name[key.removeprefix('minecraft:')]
            self.receivers[state_blocks[block.default]] = kind
        obs = blocks.by_name.get('observer')
        if obs is not None:
            for st in range(obs.minimum, obs.maximum + 1):
                props = obs.properties(st)
                if props.get('powered'):
                    self.signals[st] = directional_signal(DIRECTION[props['facing']] ^ 1, 15)
        for pblock in ('target', 'daylight_detector', 'sculk_sensor', 'calibrated_sculk_sensor'):
            blk = blocks.by_name.get(pblock)
            if blk is not None:
                for st in range(blk.minimum, blk.maximum + 1):
                    pwr = blk.properties(st).get('power', 0)
                    if pwr > 0:
                        self.signals[st] = ((pwr,) * 6, _ZERO)
        for name in ('tripwire_hook',):
            blk = blocks.by_name.get(name)
            if blk is not None:
                for st in range(blk.minimum, blk.maximum + 1):
                    props = blk.properties(st)
                    if props.get('powered'):
                        attach_face = DIRECTION[props['facing']] ^ 1
                        strong = tuple(15 if f == attach_face else 0 for f in range(6))
                        self.signals[st] = ((15,) * 6, strong)
        for name in ('detector_rail', 'lectern'):
            blk = blocks.by_name.get(name)
            if blk is not None:
                for st in range(blk.minimum, blk.maximum + 1):
                    if blk.properties(st).get('powered'):
                        self.signals[st] = ((15,) * 6, (15, 0, 0, 0, 0, 0))

    def control(self, state):
        return self.controls.get(self.blocks.state_blocks[state])

    def receiver(self, state):
        return self.receivers.get(self.blocks.state_blocks[state])

    def is_device(self, state):
        if state is None:
            return False
        block = self.blocks.state_blocks[state]
        return (block in self.controls or block in self.receivers or state in self.signals
                or state in self.rods or state in self.trapped_range or state in self.torches.states
                or self.dust.contains(state))

    def conducting(self, state):
        return bool(self.conductors[state >> 3] & (1 << (state & 7)))

    def supports_plate(self, state):
        return bool(self.plate_support[state >> 3] & (1 << (state & 7)))

    def source_signals(self, state, analog=0):
        if analog and state in self.diodes.block_entities:
            diode = self.diodes.states[state]
            if diode.powered:
                return directional_signal(diode.facing, analog)
        return self.signals.get(state, NO_SIGNAL)

    def emitted(self, state):
        if self.dust.contains(state):
            return self.dust.emitted(state)
        return self.source_signals(state)

    def _signal(self, read, position, state, face, direct, wires, chest_count, comparator_out):
        if self.dust.contains(state):
            if not wires or not self.dust.power(state) or face == 0:
                return 0
            if face >= 2:
                state = self.dust.shape(read, position, state)
            return self.dust.emitted(state)[direct][face]
        if chest_count is not None and state in self.trapped_range:
            return self.trapped_output(chest_count(position))[direct][face]
        if comparator_out is not None and state in self.diodes.block_entities:
            diode = self.diodes.states[state]
            return comparator_out(position) if diode.powered and diode.facing == face else 0
        return self.signals.get(state, NO_SIGNAL)[direct][face]

    def trapped_output(self, count):
        return self.trapped_signals[min(15, count)]

    def direct_power(self, read, position, *, wires=True, chest_count=None, comparator_out=None):
        level = 0
        for face, step in enumerate(FACES):
            neighbor = offset(position, step)
            level = max(level, self._signal(read, neighbor, read(neighbor), face, 1, wires, chest_count, comparator_out))
            if level == 15:
                break
        return level

    def signal_at(self, read, position, state, face, *, wires=True, chest_count=None, comparator_out=None):
        level = self._signal(read, position, state, face, 0, wires, chest_count, comparator_out)
        if level < 15 and self.conducting(state):
            level = max(level, self.direct_power(read, position, wires=wires, chest_count=chest_count,
                                                 comparator_out=comparator_out))
        return level

    def best_signal(self, read, position, *, wires=True, chest_count=None, comparator_out=None):
        result = 0
        for face, step in enumerate(FACES):
            neighbor = offset(position, step)
            state = read(neighbor)
            level = self.signal_at(read, neighbor, state, face, wires=wires, chest_count=chest_count,
                                   comparator_out=comparator_out)
            result = max(result, level)
            if result == 15:
                break
        return result

    def powered(self, read, position, *, chest_count=None, comparator_out=None):
        return self.best_signal(read, position, chest_count=chest_count, comparator_out=comparator_out) > 0

    def diode_input(self, read, position, diode, *, chest_count=None, comparator_out=None):
        rear = offset(position, FACES[diode.facing])
        state = read(rear)
        level = self.signal_at(read, rear, state, diode.facing, chest_count=chest_count, comparator_out=comparator_out)
        return rear, state, max(level, self.dust.power(state))

    def diode_side(self, read, position, diode, *, chest_count=None, comparator_out=None):
        level = 0
        for face in (4, 5) if diode.facing < 4 else (2, 3):
            side = offset(position, FACES[face])
            state = read(side)
            if diode.comparator:
                if state == self.power_block:
                    return 15
                if self.dust.contains(state):
                    level = max(level, self.dust.power(state))
                    continue
            elif state not in self.diodes.states:
                continue
            level = max(level, self._signal(read, side, state, face, 1, True, chest_count, comparator_out))
        return level

    def diode_priority(self, read, position, diode):
        front = diode.facing ^ 1
        target = self.diodes.states.get(read(offset(position, FACES[front])))
        return target is not None and target.facing != front

    def circuit(self, read, position, state):
        block = self.blocks.block(state)
        other = relative(position, 'down' if block.properties(state)['half'] == 'upper' else 'up')
        partner = read(other)
        if self.blocks.block(partner) is not block or block.properties(partner)['half'] == block.properties(state)['half']:
            return ()
        return (position, other)

    def pressed(self, state, value):
        return self.blocks.block(state).state(state, powered=value)

    def plate_level(self, control, count):
        if not control.max_weight:
            return int(bool(count))
        return math.ceil(f32(f32(min(count, control.max_weight) / control.max_weight) * 15))

    def sound(self, control, active):
        if control.kind == LEVER:
            return self.lever_sound, 4, .3, .6 if active else .5, 16.
        return control.sounds[active], 4, 1., 1., 16.


@lru_cache(maxsize=1)
def conductor_flags():
    return (Path(__file__).parents[1] / 'data/redstone_conductors.bin').read_bytes()


@lru_cache(maxsize=1)
def redstone_data():
    path = Path(__file__).parents[1] / 'data'
    raw = json.loads((path / 'redstone.json').read_bytes())
    return RedstoneData(raw, conductor_flags(),
                        (path / 'redstone_plate_support.bin').read_bytes(), interaction_data(),
                        (path / 'redstone_dust.bin').read_bytes())
