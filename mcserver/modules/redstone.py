"""Optional local redstone contacts and deadlines, without a global tick."""
import asyncio
from functools import partial
from itertools import product
import math
import time

from ..deadlines import DeadlineQueue
from ..events import BlockInteractEvent, BlocksChangedEvent, PlayerJoinEvent, PlayerPositionEvent
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..world.redstone import BUTTON, LEVER, NO_SIGNAL, PLATE, redstone_data
from ..world.redstone_diodes import supports_diode
from ..world.redstone_dust import HORIZONTAL, WireSections
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import FACES, _Context, offset
from .entities import living_entity_types
from .pistons import TASK as _PISTON_TASK, PistonCircuits
from .redstone_diodes import DiodeCircuits
from .redstone_torches import TorchCircuits


_CHECK, _TIMER = 0, 1
_WIRE_BATCH = (None, None, 2)
_WIRE_INPUTS = tuple((dx, dy, dz) for dx, dz in HORIZONTAL for dy in (0, -1, 1))
_WIRE_NEIGHBORS = ((0, -1, 0), (0, 1, 0)) + _WIRE_INPUTS


def _translated(box, position):
    return tuple(axis + position[index % 3] for index, axis in enumerate(box))


def _intersects(first, second):
    return all(first[i] < second[i + 3] and first[i + 3] > second[i] for i in range(3))


class _Interaction:
    __slots__ = ('owner', 'world', 'sensors', 'wire_sections', 'lease', 'position', 'state', 'control', 'player')

    def __init__(self, owner, world, sensors, wire_sections, lease, position, state, control, player):
        self.owner, self.world, self.sensors, self.lease = owner, world, sensors, lease
        self.wire_sections = wire_sections
        self.position, self.state, self.control, self.player = position, state, control, player

    def valid(self):
        return (self.owner._live(self.world)
                and self.owner._has_sensor_space(self.sensors)
                and self.owner._has_wire_space(self.wire_sections)
                and (self.lease is None or self.lease.valid()))

    def commit(self):
        if self.lease is not None:
            self.lease.commit(self.owner.clock() + self.control.ticks / 20)

    def abort(self):
        if self.lease is not None:
            self.lease.abort()

    async def publish(self):
        if (self.control is not None and self.owner._live(self.world)
                and self.world.get_block(*self.position) == self.state):
            await self.owner._sound(self.world, self.position, self.control, self.state, exclude=self.player)


class RedstoneModule:
    """Power controls, optional actor sensing and nearby native receivers."""

    def __init__(self, *, entities=None, items=None, arrows=None, max_pending=2048,
                 max_sensors=1024, max_wire_sections=1024, auto_tick=True, clock=time.monotonic):
        if type(max_sensors) is not int or not 1 <= max_sensors <= 16384:
            raise ValueError('max_sensors must be 1..16384')
        if not callable(clock):
            raise ValueError('clock must be callable')
        self.entities, self.items, self.arrows = entities, items, arrows
        self.max_sensors, self.auto_tick, self.clock = max_sensors, auto_tick, clock
        self._tick_origin = clock()
        self.wires = WireSections(max_wire_sections)
        self.queue = DeadlineQueue(self._run_job, capacity=max_pending, fanout=1, auto=False, clock=clock,
                                   reserved_key=_WIRE_BATCH)
        self.diodes = DiodeCircuits(self)
        self.torches = TorchCircuits(self)
        self.pistons = PistonCircuits(self)
        self._sensors, self._sensor_chunks, self._powered = {}, {}, set()
        self.server = None
        self._active = False
        self.capacity_hits = 0

    def setup(self, context):
        server = context.server
        if self.server is not None or not self.queue.active or hasattr(server, '_redstone'):
            raise ValueError('install one new redstone module per server')
        for provider in (self.entities, self.items, self.arrows):
            if provider is not None and (provider.server is not server or not provider._active):
                raise ValueError('install matching redstone contact providers first')
        self.data, self.basic = redstone_data(), game_data()
        self.pistons.setup()
        if self.entities is not None:
            self._living_range = math.ceil(max(kind.width for kind in living_entity_types().values()) / 2)
        self.server, self._active = server, True
        server._redstone = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        for name in ('entities', 'items', 'arrows'):
            provider = getattr(self, name)
            if provider is not None:
                provider._redstone_contact = partial(self.contact, kind=name)
                context.add_cleanup(lambda service=provider: delattr(service, '_redstone_contact'))
        context.add_cleanup(server.observe_instance_removals(self._remove_world))
        context.add_cleanup(server.observe_block_commits(self._on_edits, previous=True))
        context.add_cleanup(server.provide_block_entities(self.diodes, section_data=True))
        context.add_cleanup(server.provide_block_entities(self.pistons, section_data=True))
        context.on(BlockInteractEvent, self._on_plan, priority=70)
        context.on(PlayerJoinEvent, self._on_player, priority=85)
        context.on(PlayerPositionEvent, self._on_player, priority=85)

    def _clear(self):
        del self.server._redstone
        self.server = None

    def _live(self, world):
        return self._active and world is not None and self.server.instances.get(world.name) is world

    def _wake(self):
        if self.auto_tick and not self.queue.auto:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            self.queue.auto = True
            self.queue._ensure_worker()

    def _reserve(self, key):
        self._wake()
        try:
            return self.queue.reserve(key)
        except MemoryError:
            self.capacity_hits += 1
            return None

    def _schedule(self, key, delay=0., *, deadline=None, priority=0):
        if key in self.queue.pending:
            self._wake()
            return True
        lease = self._reserve(key)
        if lease is None:
            return False
        try:
            lease.commit(self.clock() + delay if deadline is None else deadline, priority=priority)
        finally:
            lease.abort()
        return True

    def _now_tick(self):
        return max(0, math.floor((self.clock() - self._tick_origin) * 20 + 1e-6))

    def _schedule_ticks(self, key, ticks, *, priority=0):
        deadline = self._tick_origin + (self._now_tick() + ticks) / 20
        return self._schedule(key, deadline=deadline, priority=priority)

    def press_button(self, context, position, state):
        control = self.data.control(state)
        if not self._live(context.instance) or control is None or control.kind != BUTTON:
            return False
        if state not in self.data.signals:
            context.put(position, self.data.pressed(state, True))
        return True

    def _has_sensor_space(self, keys):
        return len(self._sensors) + sum(key not in self._sensors for key in keys) <= self.max_sensors

    def _has_wire_space(self, keys):
        return not keys or len(self.wires.members) + sum(key not in self.wires.members for key in keys) <= self.wires.capacity

    def _on_plan(self, event):
        world = event.player.instance
        if event.cancelled or not self._live(world):
            return
        self.diodes.prepare_interaction(event, world)
        if event.cancelled:
            return
        sensors, wire_sections = [], None
        lease, control, pressed = None, None, None
        for position, old, state in event.changes:
            if self.data.dust.contains(state) and not self.data.dust.contains(old):
                if wire_sections is None:
                    wire_sections = set()
                wire_sections.add(self.wires.key(world, position))
            source = self.data.control(state)
            if source is None:
                continue
            if source.sensor and (world, position) not in self._sensors:
                sensors.append((world, position))
            if (event.action == 'interact' and position == event.position
                    and self.data.control(old) is source and source.kind in (BUTTON, LEVER)):
                control, pressed = source, state
        if not self._has_sensor_space(sensors) or not self._has_wire_space(wire_sections):
            event.cancelled = True
            self.capacity_hits += 1
            return
        if control is not None and control.kind == BUTTON:
            lease = self._reserve((world, event.position, _TIMER))
            if lease is None:
                event.cancelled = True
                return
        if sensors or wire_sections or control is not None:
            effect = _Interaction(self, world, tuple(sensors), wire_sections, lease,
                                  event.position, pressed, control, event.player)
            try:
                event.add_effect(effect)
            except BaseException:
                effect.abort()
                raise

    def _inside(self, world, position):
        x, y, z = position
        return (world.encoder.min_y <= y < world.encoder.min_y + world.encoder.height
                and abs(x) < 30000000 and abs(z) < 30000000)

    def _read(self, world, position):
        return world.get_block(*position) if self._inside(world, position) else 0

    @staticmethod
    def _chunk(key):
        world, (x, _, z) = key
        return world, x // 16, z // 16

    def _forget_sensor(self, key):
        if self._sensors.pop(key, None) is None:
            return
        chunk = self._chunk(key)
        remaining = self._sensor_chunks[chunk] - 1
        if remaining:
            self._sensor_chunks[chunk] = remaining
        else:
            del self._sensor_chunks[chunk]

    def _remember_sensor(self, key, state):
        if key not in self._sensors:
            if not self._has_sensor_space((key,)):
                self.capacity_hits += 1
                return False
            chunk = self._chunk(key)
            self._sensor_chunks[chunk] = self._sensor_chunks.get(chunk, 0) + 1
        self._sensors[key] = state
        return True

    def _receiver(self, world, position, state):
        key = world, position
        kind = self.data.receiver(state)
        if kind is not None:
            if kind == 'lamp':
                powered = state == self.data.lamp_on
            else:
                properties = self.data.blocks.properties(state)
                powered = not properties['enabled'] if kind == 'hopper' else properties['powered']
            if powered:
                if key in self._powered or len(self._powered) < self.queue.capacity:
                    self._powered.add(key)
                else:
                    self.capacity_hits += 1
                return
        self._powered.discard(key)

    def _receiver_check(self, world, position, *, wires=True):
        state = self._read(world, position)
        tnt = getattr(self.server,'_tnt',None)
        if tnt is not None and state in tnt.states:
            tnt.power_check(world,position)
            return
        mech = getattr(self.server,'_mechanisms',None)
        if mech is not None and state in mech.receiver_states:
            mech.power_check(world,position)
            return
        if mech is not None:
            below = (position[0], position[1] - 1, position[2])
            if self._inside(world, below) and self._read(world, below) in mech.qc_states:
                mech.power_check(world, below)
        if self.data.dust.contains(state):
            if wires:
                self._mark_wire(world, position)
        elif (diode := self.data.diodes.states.get(state)) is not None:
            self.diodes.check(world, position, diode)
        elif (torch := self.data.torches.states.get(state)) is not None:
            self.torches.check(world, position, torch)
        elif state in self.pistons.data.bases:
            self.pistons.check(world, position)
        elif self.data.receiver(state) is not None:
            self._schedule((world, position, _CHECK))

    def _neighbors(self, world, position, *, wires=True):
        for step in FACES:
            self._receiver_check(world, offset(position, step), wires=wires)
        mech = getattr(self.server, '_mechanisms', None)
        if mech is not None:
            below = (position[0], position[1] - 1, position[2])
            if self._inside(world, below) and self._read(world, below) in mech.qc_states:
                mech.power_check(world, below)
        self.pistons.signals_changed(world, position)

    def _notify_outputs(self, world, position, before, after, *, wires):
        for face, step in enumerate(FACES):
            toward_source = face ^ 1
            neighbor = offset(position, step)
            if before[0][toward_source] != after[0][toward_source]:
                self._receiver_check(world, neighbor, wires=wires)
            if (before[1][toward_source] != after[1][toward_source]
                    and self.data.conducting(self._read(world, neighbor))):
                self._neighbors(world, neighbor, wires=wires)
        self.pistons.signals_changed(world, position)

    def _signals_changed(self, world, position, old, state):
        kinds = self.data.diodes.block_entities
        level = self.diodes.output(world, position) if old in kinds or state in kinds else 0
        before = self.data.source_signals(old, level)
        after = self.data.source_signals(state, level)
        was_trapped, trapped = old in self.data.trapped_range, state in self.data.trapped_range
        if was_trapped != trapped and (count := self._chest_counts(world)) is not None:
            output = self.data.trapped_output(count(position))
            if was_trapped:
                before = output
            else:
                after = output
        if before != after:
            self._notify_outputs(world, position, before, after, wires=True)
        # Dust samples other wires directly. Lamps, doors and gates only need on/off changes.
        dust = self.data.dust
        if dust.output_mask(old) != dust.output_mask(state):
            before = dust.emitted(old) if dust.contains(old) else NO_SIGNAL
            after = dust.emitted(state) if dust.contains(state) else NO_SIGNAL
            self._notify_outputs(world, position, before, after, wires=False)
        if (self.data.conducting(old) != self.data.conducting(state)
                and (self.wires.members or self.data.direct_power(
                    lambda pos: self._read(world, pos), position, chest_count=self._chest_counts(world),
                    comparator_out=self.diodes.reader(world)))):
            self._neighbors(world, position)

    def _chest_counts(self, world):
        provider = getattr(self.server, '_chest_containers', None)
        return partial(provider._lid_count, world) if provider is not None and provider._lid_chunks else None

    def chest_signal_changed(self, world, position, before, after):
        if not self._live(world):
            return
        old, new = self.data.trapped_output(before), self.data.trapped_output(after)
        if old != new:
            self._notify_outputs(world, position, old, new, wires=True)
            self._kick_wires()

    def _mark_wire(self, world, position, *, shape=False):
        if self.wires.mark(world, position, enroll=True, shape=shape):
            return True
        self.capacity_hits += 1
        return False

    def _kick_wires(self):
        if self._active and self.wires.pending:
            self._schedule(_WIRE_BATCH)

    def _wire_change(self, world, position, old, state):
        dust = self.data.dust
        before, after = dust.contains(old), dust.contains(state)
        topology = not (before and after)
        if after:
            shape = topology or dust.with_power(old, dust.power(state)) != state
            self._mark_wire(world, position, shape=shape)
            if before and dust.power(old) == dust.power(state):
                return
        elif before:
            self.wires.forget(world, position)
        elif (not self.wires.members or
              (dust.traits(old) == dust.traits(state) and self.data.conducting(old) == self.data.conducting(state))):
            return
        for step in _WIRE_NEIGHBORS if topology else _WIRE_INPUTS:
            neighbor = offset(position, step)
            if self.wires.mark(world, neighbor, shape=topology):
                continue
            if (before or after) and dust.contains(self._read(world, neighbor)):
                self._mark_wire(world, neighbor, shape=topology)

    def _on_edits(self, world, changes, reset):
        if not self._live(world):
            return
        if changes is None:
            self._reset(world, reset)
            return
        # Release capacity first so that moving a circuit is independent of edit order.
        if self.diodes.has_comparators:
            self.diodes.release_replaced(world, changes)
        if self._sensors or self.wires.members:
            for x, y, z, old, state in changes:
                if self.data.dust.contains(old) and not self.data.dust.contains(state):
                    self.wires.forget(world, (x, y, z))
                if not self._sensors:
                    continue
                prior = self.data.control(old)
                if prior is not None and prior.sensor:
                    updated = self.data.control(state)
                    if updated is None or not updated.sensor:
                        self._forget_sensor((world, (x, y, z)))
        for x, y, z, old, state in changes:
            if old == state:
                continue
            position = (x, y, z)
            tnt = getattr(self.server,'_tnt',None)
            if tnt is not None and state in tnt.states:
                tnt.power_check(world,position)
            mech = getattr(self.server,'_mechanisms',None)
            if mech is not None and state in mech.receiver_states:
                mech.power_check(world,position)
            self._wire_change(world, position, old, state)
            prior, control = self.data.control(old), self.data.control(state)
            kind, old_kind = self.data.receiver(state), self.data.receiver(old)
            if prior is not control or kind != old_kind:
                timer = world, position, _TIMER
                # A player press has reserved an uncommitted timer for this key.
                self.queue.discard(timer)
            if kind is not None or old_kind is not None:
                self._receiver(world, position, state)
                if (kind not in (None, 'repeater', 'comparator')
                        and self.data.blocks.block(old) is not self.data.blocks.block(state)):
                    self._schedule((world, position, _CHECK))
            if control is not None:
                if control.sensor:
                    key = world, position
                    changed = prior is not control or key not in self._sensors
                    if self._remember_sensor(key, state) and changed:
                        self._schedule((world, position, _CHECK))
                if control.kind != LEVER:
                    key = world, position, _TIMER
                    if state not in self.data.signals:
                        self.queue.discard(key)
                    elif key not in self.queue.slots:
                        self._schedule(key, control.ticks / 20)
            self._signals_changed(world, position, old, state)
            states = self.data.diodes.states
            if old in states or state in states:
                self.diodes.edited(world, position, states.get(old), states.get(state))
            torches = self.data.torches.states
            if old in torches or state in torches:
                self.torches.edited(world, position, torches.get(old), torches.get(state))
            self.torches.support_changed(world, position, old, state)
            if supports_diode(old) and not supports_diode(state):
                above = offset(position, FACES[1])
                if (device := states.get(self._read(world, above))) is not None:
                    self.diodes.check(world, above, device)
            if self.diodes.has_comparators:
                self.diodes.source_changed(world, position)
            self.pistons.edited(world, position, old, state)
        self._kick_wires()

    def _reset(self, world, chunk):
        def affected(position):
            return chunk is None or (position[0] // 16, position[2] // 16) == chunk
        for key in tuple(self.queue.pending):
            if (key[0] is world and affected(key[1])
                    and (key[2] != _PISTON_TASK or (world, key[1]) not in self.pistons.phases)):
                self.queue.discard(key)
        for key in tuple(self._sensors):
            if key[0] is world and affected(key[1]):
                self._forget_sensor(key)
        for key in tuple(self._powered):
            owner, position = key
            if owner is not world:
                continue
            if affected(position):
                self._powered.discard(key)
            elif (chunk[0]*16-2 <= position[0] <= chunk[0]*16+17
                  and chunk[1]*16-2 <= position[2] <= chunk[1]*16+17):
                self._schedule((world, position, _CHECK))
        self.wires.reset(world, chunk)
        self.diodes.reset(world, chunk)
        self.torches.reset(world, chunk)
        self.pistons.reset(world, chunk)
        self._kick_wires()

    def _remove_world(self, world):
        self.wires.remove_world(world)
        self._reset(world, None)

    def refresh_at(self, world, position):
        """Enroll a pre-existing control and refresh its local receivers."""
        if not self._live(world) or not self._inside(world, position):
            raise ValueError('redstone requires a position in a current instance')
        state = world.get_block(*position)
        if state in self.pistons.data.bases:
            return self.pistons.check(world, position)
        if self.data.dust.contains(state):
            self._wire_change(world, position, 0, state)
            self._signals_changed(world, position, 0, state)
            self._kick_wires()
            return self.wires.key(world, position) in self.wires.members
        if self.data.is_device(state):
            self._on_edits(world, ((*position, 0, state),), None)
            return self._schedule((world, position, _CHECK))
        return False

    def powered_at(self, world, position):
        return self.data.powered(lambda pos: self._read(world, pos), position, chest_count=self._chest_counts(world),
                                 comparator_out=self.diodes.reader(world))

    def _is_device(self, state):
        return self.data.is_device(state) or self.pistons.data.is_device(state)

    def _on_player(self, event):
        self._wake()
        self.contact(event.player, 'player')

    def _body(self, actor, kind):
        x, y, z = actor.position
        if kind == 'player':
            half, height = .3, 1.8
        elif kind == 'entities':
            half, height = actor.kind.width / 2, actor.kind.height
        elif kind == 'items':
            half, height = self.items._data['width'] / 2, self.items._data['height']
        else:
            half, height = .25, .5
        return x-half, y, z-half, x+half, y+height, z+half

    def _touches(self, actor, kind, box):
        if kind == 'player':
            if actor.game_mode == 3 or not actor.can_interact:
                return False
        elif not actor.alive or (kind == 'entities' and actor.dead):
            return False
        return _intersects(self._body(actor, kind), box)

    def contact(self, actor, kind):
        """Schedule inactive devices touched by an accepted actor position."""
        if kind == 'player' and (actor.game_mode == 3 or not actor.can_interact):
            return
        mech = getattr(self.server, '_mechanisms', None)
        if mech is not None and mech._active and mech.contact_chunks:
            mech.on_entity_contact(actor, kind)
        if not self._sensor_chunks or not self._live(actor.instance):
            return
        world = actor.instance
        body = self._body(actor, kind)
        x, y, z, xa, ya, za = map(math.floor, body)
        if not any((world, cx, cz) in self._sensor_chunks
                   for cx,cz in product(range(x//16,xa//16+1), range(z//16,za//16+1))):
            return
        for position in product(range(x,xa+1), range(y,ya+1), range(z,za+1)):
            state = self._sensors.get((world, position))
            if state is None or state in self.data.signals:
                continue
            control = self.data.control(state)
            if control.kind == BUTTON and kind != 'arrows':
                continue
            if control.living_only and kind not in ('player', 'entities'):
                continue
            box = self.data.touch_box if control.kind == PLATE else self.data.shapes[state]
            if _intersects(body, _translated(box, position)):
                self._schedule((world, position, _CHECK))

    def _near(self, world, position, kind):
        provider = getattr(self, kind)
        if provider is None or not provider._active:
            return
        x,y,z = position
        if kind == 'entities':
            reach = self._living_range
            keys = ((world,a,b) for a,b in product(range((x-reach)//16,(x+reach+1)//16+1),
                                                     range((z-reach)//16,(z+reach+1)//16+1)))
            entities = provider._entities
        else:
            keys = ((world,a,b,c) for a,b,c in product(range((x-1)//4,(x+1)//4+1),
                                                       range((y-1)//4,(y+1)//4+1),
                                                       range((z-1)//4,(z+1)//4+1)))
            entities = provider._items
        for key in keys:
            for identity in provider._cells.get(key, ()):
                yield entities[identity]

    def _count(self, world, position, control, box):
        box = _translated(box, position)
        if control.kind == BUTTON:
            return int(any(self._touches(actor, 'arrows', box) for actor in self._near(world, position, 'arrows')))
        count, limit = 0, control.max_weight or 1
        for player in world.players:
            if player.instance is world and self._touches(player, 'player', box):
                count += 1
                if count >= limit:
                    return count
        kinds = ('entities',) if control.living_only else ('entities', 'items', 'arrows')
        for kind in kinds:
            for actor in self._near(world, position, kind):
                if self._touches(actor, kind, box):
                    count += 1
                    if count >= limit:
                        return count
        return count

    async def _sound(self, world, position, control, state, *, exclude=None):
        profile = self.data.sound(control, state in self.data.signals)
        await broadcast_block_sound(world, position, profile, exclude=exclude)

    async def _break_unsupported(self, context, position, item_name):
        world = context.instance
        drops = None
        try:
            if self.items is not None and self.items._active and world_game_rule(world, 'block_drops', True):
                stack = self.items.inventory.item(item_name)
                origin = tuple(coordinate + .5 for coordinate in position)
                drops = self.items.reserve(world, ((stack, origin, (0., .1, 0.)),))
                drops.prepare()
            context.put(position, 0)
            await self._commit(context, drops=drops)
        except MemoryError:
            self.capacity_hits += 1
        finally:
            if drops is not None:
                drops.abort()

    async def _commit(self, context, *, control=None, position=None, timer=None, drops=None, on_commit=None,
                      before_publish=None):
        world, changes, previous = context.instance, context.changes, context.expected
        lease = None
        try:
            if timer is not None and timer not in self.queue.pending:
                lease = self._reserve(timer)
                if lease is None:
                    return
            committed = changes and world.set_blocks(
                ((*pos, state, self.basic.fluid(state)) for pos,state in changes.items()), expected=previous,
            )
            if changes and not committed:
                if position is not None:
                    self._schedule((world, position, _CHECK))
                return False
            if lease is not None:
                lease.commit(self.clock() + control.ticks / 20)
            if on_commit is not None:
                on_commit()
            if committed:
                if drops is not None:
                    drops.commit()
                events = self.server.events
                try:
                    if before_publish is not None:
                        await before_publish()
                    if events.has(BlocksChangedEvent):
                        await events.emit(BlocksChangedEvent(world, tuple((pos,previous[pos],state) for pos,state in changes.items())))
                finally:
                    try:
                        await broadcast_changes(world, changes, previous=previous)
                    finally:
                        if drops is not None:
                            await drops.publish()
                if (control is not None and self._live(world) and world.get_block(*position) == changes[position]
                        and bool(self.data.emitted(previous[position])[0][0]) != bool(self.data.emitted(changes[position])[0][0])):
                    await self._sound(world, position, control, changes[position])
            return True
        finally:
            if lease is not None:
                lease.abort()

    async def _wire_batch(self):
        if not self.wires.pending:
            return
        world, positions = self.wires.take()
        if not self._live(world):
            self.wires.remove_world(world)
            self._kick_wires()
            return
        dust, context = self.data.dust, _Context(world)
        chest_count = self._chest_counts(world)
        comparator_out = self.diodes.reader(world)
        removed, drops = [], None
        try:
            for pos, check_shape in positions:
                state = context.read(pos)
                if not dust.contains(state):
                    self.wires.forget(world, pos)
                elif check_shape and not dust.traits(context.read(offset(pos, FACES[0]))) & 1:
                    context.put(pos, 0)
                    removed.append(pos)
                else:
                    shaped = dust.shape(context.read, pos, state) if check_shape else state
                    external = self.data.best_signal(context.read, pos, wires=False, chest_count=chest_count,
                                                     comparator_out=comparator_out)
                    level = dust.target(context.read, pos, external)
                    context.put(pos, dust.with_power(shaped, level))
            if removed and self.items is not None and self.items._active:
                stack = self.items.inventory.item('redstone')
                drops = self.items.reserve(world, ((stack, tuple(v+.5 for v in pos), (0.,.1,0.)) for pos in removed))
                drops.prepare()
            if context.changes and not await self._commit(context, drops=drops):
                for pos, shape in positions:
                    self.wires.mark(world, pos, shape=shape)
        except BaseException:
            if self._live(world):
                for pos, shape in positions:
                    self.wires.mark(world, pos, shape=shape)
            raise
        finally:
            if drops is not None:
                drops.abort()
            self._kick_wires()

    async def _run_job(self, key):
        if key == _WIRE_BATCH:
            await self._wire_batch()
            return
        world, position, task = key
        if not self._live(world):
            return
        context = _Context(world)
        state = context.read(position)
        if task == _PISTON_TASK:
            await self.pistons.run(context, position, self.pistons.data.bases.get(state))
            return
        if (diode := self.data.diodes.states.get(state)) is not None:
            await self.diodes.run(context, position, state, diode, task)
            return
        if (torch := self.data.torches.states.get(state)) is not None:
            await self.torches.run(context, position, torch, task)
            return
        control = self.data.control(state)
        timer = world, position, _TIMER
        if control is not None and control.kind != LEVER:
            if control.kind == BUTTON:
                active = state in self.data.signals
                if task == _CHECK and (active or not control.arrows):
                    return
                pressed = bool(control.arrows and self._count(world, position, control, self.data.shapes[state]))
                next_state = self.data.pressed(state, pressed)
            else:
                count = self._count(world, position, control, self.data.touch_box)
                next_state = control.states[self.data.plate_level(control, count)]
            context.put(position, next_state)
            if next_state not in self.data.signals:
                self.queue.discard(timer)
                timer = None
            await self._commit(context, control=control, position=position, timer=timer)
            return
        kind = self.data.receiver(state)
        if kind is None:
            return
        positions = self.data.circuit(context.read, position, state) if kind == 'door' else (position,)
        chest_count = self._chest_counts(world)
        comparator_out = self.diodes.reader(world)
        powered = any(self.data.powered(context.read, pos, chest_count=chest_count, comparator_out=comparator_out)
                      for pos in positions)
        if kind == 'lamp':
            if powered:
                self.queue.discard(timer)
                context.put(position, self.data.lamp_on)
            elif state == self.data.lamp_on:
                if task == _CHECK:
                    self._schedule(timer, self.data.lamp_delay)
                    return
                context.put(position, self.data.lamp_off)
        elif kind == 'hopper':
            if self.data.blocks.properties(state)['enabled'] == powered:
                context.put(position, self.data.blocks.with_properties(state, enabled=not powered))
        else:
            for pos in positions:
                current = context.read(pos)
                block = self.data.blocks.block(current)
                if block.properties(current)['powered'] != powered:
                    context.put(pos, block.state(current, powered=powered, open=powered))
        await self._commit(context, position=position)

    async def tick(self):
        """Process one bounded batch of currently due redstone work."""
        return await self.queue.step()

    async def close(self):
        self._active = False
        await self.queue.close()
        await self.pistons.close()
        self._sensors.clear()
        self._sensor_chunks.clear()
        self._powered.clear()
        self.diodes.clear()
        self.torches.recent.clear()
        self.wires.members.clear()
        self.wires.pending.clear()
        self.wires.reshape.clear()
