"""Event-driven repeater and comparator jobs attached to the redstone queue."""
from functools import partial
from itertools import chain

from ..protocol.packets.signs import BlockEntityData
from ..world.chests import is_chest, is_shulker_box, layout, same_storage
from ..world.redstone import NO_SIGNAL
from ..world.redstone_diodes import comparison, container_signal, directional_signal, supports_diode
from .block_interaction import broadcast_block_sound
from .block_rules import FACES, offset


CHECK, TRANSITION, MODE = 3, 4, 5
FURNACES = frozenset(('furnace', 'blast_furnace', 'smoker'))


class _ComparatorInteraction:
    __slots__ = ('circuits', 'world', 'position', 'player', 'subtract', 'added', 'removed')

    def __init__(self, circuits, event, world, subtract, added, removed):
        self.circuits, self.player = circuits, event.player
        self.world, self.position, self.subtract = world, event.position, subtract
        self.added, self.removed = added, removed

    def valid(self):
        circuit, world = self.circuits, self.world
        added = sum(not circuit._known(world, pos) for pos in self.added)
        removed = sum(circuit._known(world, pos) for pos in self.removed)
        return (circuit.owner._live(world)
                and circuit.count + added - removed <= circuit.owner.queue.capacity)

    def commit(self):
        pass

    def abort(self):
        pass

    async def publish(self):
        owner = self.circuits.owner
        if self.subtract is None or not owner._live(self.world):
            return
        state = owner.data.diodes.states.get(self.world.get_block(*self.position))
        if state is not None and state.comparator and state.subtract == self.subtract:
            profile = owner.data.diodes.sound, 4, .3, .55 if self.subtract else .5, 16.
            await broadcast_block_sound(self.world, self.position, profile, exclude=self.player)


class DiodeCircuits:
    def __init__(self, owner):
        self.owner = owner
        self.origin = owner._tick_origin
        self.chunks = {}
        self.outputs = {}
        self.count = 0

    @property
    def has_comparators(self):
        return bool(self.chunks)

    @staticmethod
    def _chunk(world, position):
        return world, position[0] // 16, position[2] // 16

    def _known(self, world, position):
        return position in self.chunks.get(self._chunk(world, position), ())

    def _enroll(self, world, position):
        if self._known(world, position):
            return True
        if self.count >= self.owner.queue.capacity:
            self.owner.capacity_hits += 1
            return False
        self.chunks.setdefault(self._chunk(world, position), set()).add(position)
        self.count += 1
        return True

    def _unlink(self, world, position):
        chunk = self._chunk(world, position)
        rows = self.chunks.get(chunk)
        if rows is not None and position in rows:
            rows.remove(position)
            self.count -= 1
            if not rows:
                self.chunks.pop(chunk)

    def _forget(self, world, position):
        self._unlink(world, position)
        return self.outputs.pop((world, position), None)

    def output(self, world, position):
        current = self.outputs.get((world, position))
        return current[1] if current is not None else 0

    def reader(self, world):
        return partial(self.output, world) if self.outputs else None

    def prepare_interaction(self, event, world):
        data = self.owner.data.diodes
        added, removed, subtract = [], [], None
        for position, old, state in event.changes:
            before, after = old in data.block_entities, state in data.block_entities
            if before != after:
                (added if after else removed).append(position)
            elif after and event.action == 'interact' and position == event.position:
                mode = data.states[state].subtract
                if mode != data.states[old].subtract:
                    subtract = mode
        if not added and not removed and subtract is None:
            return
        effect = _ComparatorInteraction(self, event, world, subtract, tuple(added), tuple(removed))
        if not effect.valid():
            event.cancelled = True
            self.owner.capacity_hits += 1
        else:
            event.add_effect(effect)

    def release_replaced(self, world, changes):
        kinds = self.owner.data.diodes.block_entities
        for x, y, z, old, state in changes:
            if old in kinds and state not in kinds:
                self._unlink(world, (x, y, z))

    def _schedule_tick(self, world, position, delay, priority):
        return self.owner._schedule_ticks((world, position, TRANSITION), delay, priority=priority)

    def _analog_at(self, read, world, position, state):
        owner, data = self.owner, self.owner.data
        level = data.diodes.analog.get(state)
        if level is not None:
            return level
        name = data.blocks.block(state).name
        if is_chest(name):
            positions = layout(read, position, data.blocks, state) or (position,)
            kind, size = 'container', 27 * len(positions)
        elif name == 'barrel' or is_shulker_box(name):
            positions, kind, size = (position,), 'container', 27
        elif name == 'hopper':
            positions, kind, size = (position,), 'hopper', 5
        elif name in FURNACES:
            positions, kind, size = (position,), 'processing', 3
        elif name in ('decorated_pot', 'chiseled_bookshelf'):
            decor = getattr(owner.server, '_decor_blocks', None)
            if decor is not None and decor._active:
                val = decor.analog_at(world, position, state, name)
                if val is not None:
                    return val
            return 0
        elif name in ('sculk_sensor', 'calibrated_sculk_sensor'):
            sculk = getattr(owner.server, '_sculk_conduit', None)
            if sculk is not None and sculk._active:
                return sculk.analog_at(world, position, state, name)
            return 0
        elif name in ('dispenser', 'dropper', 'crafter', 'jukebox', 'lectern', 'detector_rail') or name.endswith('copper_bulb'):
            if name == 'lectern':
                decor = getattr(owner.server, '_decor_blocks', None)
                if decor is not None and decor._active:
                    val = decor.analog_at(world, position, state, name)
                    if val is not None:
                        return val
            mech = getattr(owner.server, '_mechanisms', None)
            if mech is not None and mech._active:
                return mech.analog_at(world, position, state, name)
            return 0
        else:
            return None
        for service in getattr(owner.server, '_container_modules', ()):
            if service.service_kind == kind and service._active and service.block_access:
                parts = (service._blocks.get((world, *pos)) for pos in positions)
                slots = chain.from_iterable(part._slots for part in parts
                                            if part is not None and same_storage(part.block_name, name))
                return container_signal(slots, size, owner.basic.item_stacks)
        return 0

    def _input(self, read, world, position, diode, chest_count, comparator_out):
        data = self.owner.data
        rear, state, level = data.diode_input(read, position, diode, chest_count=chest_count,
                                            comparator_out=comparator_out)
        if diode.comparator:
            analog = self._analog_at(read, world, rear, state)
            if analog is None and level < 15 and data.conducting(state):
                behind = offset(rear, FACES[diode.facing])
                analog = self._analog_at(read, world, behind, read(behind))
                frames = getattr(self.owner.server, '_item_frames', None)
                if frames is not None and (frame := frames.analog_at(world, behind, diode.facing)) is not None:
                    analog = frame if analog is None else max(frame, analog)
            if analog is not None:
                level = analog
        return level

    def check(self, world, position, diode, *, placed=False):
        owner, data = self.owner, self.owner.data
        read = partial(owner._read, world)
        if not supports_diode(read(offset(position, FACES[0]))):
            owner._schedule((world, position, CHECK))
            return
        if diode.comparator and not self._enroll(world, position):
            return
        if diode.comparator and (world, position, TRANSITION) in owner.queue.pending:
            return
        chest_count, comparator_out = owner._chest_counts(world), self.reader(world)
        side = data.diode_side(read, position, diode, chest_count=chest_count, comparator_out=comparator_out)
        if not diode.comparator:
            if diode.locked != bool(side):
                owner._schedule((world, position, CHECK))
            if side:
                return
        if (world, position, TRANSITION) in owner.queue.pending:
            return
        rear = self._input(read, world, position, diode, chest_count, comparator_out)
        value = comparison(rear, side, diode.subtract) if diode.comparator else rear
        if bool(value) == diode.powered and (not diode.comparator or self.output(world, position) == value):
            return
        if placed and value:
            self._schedule_tick(world, position, 1, 0)
            return
        prioritize = data.diode_priority(read, position, diode)
        if diode.comparator:
            priority = -1 if prioritize else 0
        else:
            priority = -3 if prioritize else -2 if diode.powered else -1
        self._schedule_tick(world, position, diode.delay, priority)

    def edited(self, world, position, before, after):
        if before is not None and (after is None or before.comparator != after.comparator):
            for task in (CHECK, TRANSITION, MODE):
                self.owner.queue.discard((world, position, task))
            if before.comparator:
                self._forget(world, position)
        if after is None:
            return
        placed = before is None or before.comparator != after.comparator
        if not placed and after.comparator and before.facing != after.facing:
            key = world, position
            if key in self.outputs:
                self.outputs[key] = after.facing, self.outputs[key][1]
        if not placed and after.comparator and before.subtract != after.subtract:
            self.owner._schedule((world, position, MODE))
        elif placed or before.facing != after.facing or before.locked != after.locked or before.delay != after.delay:
            self.check(world, position, after, placed=placed)

    def source_changed(self, world, position):
        """Recheck an affected comparator, including behind one solid block."""
        owner = self.owner
        if not self.chunks or not owner._live(world):
            return
        for face in range(2, 6):
            near = offset(position, FACES[face])
            far = offset(near, FACES[face])
            for candidate in (near, far):
                if self._known(world, candidate):
                    diode = owner.data.diodes.states.get(owner._read(world, candidate))
                    if diode is not None and diode.comparator and (candidate == near or diode.facing == (face ^ 1)):
                        self.check(world, candidate, diode)

    def _set_output(self, world, position, state, value):
        owner = self.owner
        if owner._read(world, position) != state:
            return
        before = self.output(world, position)
        if before == value:
            return
        diode = owner.data.diodes.states[state]
        key = world, position
        if value:
            self.outputs[key] = diode.facing, value
        else:
            self.outputs.pop(key, None)
        a = owner.data.source_signals(state, before)
        b = owner.data.source_signals(state, value)
        if a != b:
            owner._notify_outputs(world, position, a, b, wires=True)
            owner._kick_wires()

    async def run(self, context, position, state, diode, task):
        owner, data = self.owner, self.owner.data
        world, read = context.instance, context.read
        if not supports_diode(read(offset(position, FACES[0]))):
            owner.queue.discard((world, position, TRANSITION))
            await owner._break_unsupported(context, position, 'comparator' if diode.comparator else 'repeater')
            return
        chest_count, comparator_out = owner._chest_counts(world), self.reader(world)
        side = data.diode_side(read, position, diode, chest_count=chest_count, comparator_out=comparator_out)
        if diode.comparator:
            if task not in (TRANSITION, MODE) or not self._enroll(world, position):
                self.check(world, position, diode)
                return
            rear = self._input(read, world, position, diode, chest_count, comparator_out)
            value = comparison(rear, side, diode.subtract)
            updated = data.blocks.with_properties(state, powered=bool(value))
            context.put(position, updated)
            await owner._commit(context, on_commit=lambda: self._set_output(world, position, updated, value))
            return
        locked = bool(side)
        powered = diode.powered
        pulse_off = False
        if task == TRANSITION and not locked:
            rear = self._input(read, world, position, diode, chest_count, comparator_out)
            powered = bool(rear) or not diode.powered
            pulse_off = powered and not rear
        updated = data.blocks.with_properties(state, locked=locked, powered=powered)
        context.put(position, updated)

        def schedule_release():
            if owner._live(world) and owner._read(world, position) == updated:
                self._schedule_tick(world, position, diode.delay, -2)

        await owner._commit(context, on_commit=schedule_release if pulse_off else None)

    def chunk_block_entities(self, world, cx, cz, sections):
        if (world, cx, cz) not in self.chunks:
            return
        kinds = self.owner.data.diodes.block_entities
        for x, y, z, kind in world.encoder.select_blocks(sections, kinds):
            yield BlockEntityData((cx * 16 + x, y, cz * 16 + z), kind, b'\0')

    def block_entity_at(self, world, position):
        if self._known(world, position):
            kind = self.owner.data.diodes.block_entities.get(world.get_block(*position))
            if kind is not None:
                return BlockEntityData(position, kind, b'\0')
        return None

    def reset(self, world, chunk):
        owner = self.owner
        for key, positions in tuple(self.chunks.items()):
            if key[0] is world and (chunk is None or key[1:] == chunk):
                for position in tuple(positions):
                    old = self._forget(world, position)
                    if owner._live(world):
                        if old is not None:
                            owner._notify_outputs(world, position, directional_signal(*old), NO_SIGNAL, wires=True)
                        diode = owner.data.diodes.states.get(owner._read(world, position))
                        if diode is not None and diode.comparator:
                            self.check(world, position, diode)
        if chunk is not None:
            for (level, cx, cz), positions in tuple(self.chunks.items()):
                if level is world and max(abs(cx - chunk[0]), abs(cz - chunk[1])) <= 1:
                    for position in tuple(positions):
                        state = owner.data.diodes.states.get(owner._read(world, position))
                        if state is not None and state.comparator:
                            self.check(world, position, state)

    def clear(self):
        self.chunks.clear()
        self.outputs.clear()
        self.count = 0
