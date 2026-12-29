"""Opt-in, bounded two-way End gateways. No polling or per-player timers."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from math import floor
import time

from ..events import BlocksChangedEvent, PlayerPositionEvent, PlayerViewEvent
from ..interaction_data import interaction_data
from ..protocol import nbt
from ..protocol.packets.block_events import BlockAction
from ..protocol.packets.gameplay import LevelEvent
from ..protocol.packets.signs import BlockEntityData
from ..world.blocks import AIR_STATES
from ..world.end import EndGenerator
from ..world.end_gateway import bounds, frame, gateway_ring, inside, landing, outer_sites
from .block_interaction import broadcast_changes


# 26.1 BuiltInRegistries and packets captured by tools/ExportEndGateway.java.
GATEWAY_ENTITY, GATEWAY_BLOCK = 22, 667


def gateway_data(position, age, target):
    fields = {}
    if target is not None:
        fields['exit_portal'] = {'type':'intArray', 'value':target}
    fields['Age'] = {'type':'long', 'value':age}
    return BlockEntityData(position, GATEWAY_ENTITY, nbt.encode_network_nbt(nbt.Compound(fields)))


@dataclass(slots=True)
class _Gate:
    created: float
    target: tuple | None = None
    cooldown: float = 0.
    busy: bool = False
    waiting: int = 0


class EndGatewayModule:
    def __init__(self, *, max_pairs=20, clock=time.monotonic):
        if type(max_pairs) is not int or not 1 <= max_pairs <= 1024:
            raise ValueError('invalid gateway capacity')
        self.clock, self.max_pairs = clock, max_pairs
        self.server = None
        self._gates, self._columns = {}, {}
        self._pending, self._cooldowns = {}, OrderedDict()
        self._pairs = 0

    def setup(self, context):
        if self.server is not None:
            raise ValueError('gateway module already installed')
        context.provide('end_gateways', self)
        self.server = context.server
        blocks = interaction_data().by_name
        self.state = blocks['end_gateway'].default
        self.bedrock = blocks['bedrock'].default
        context.add_cleanup(self._clear)
        context.add_cleanup(self.server.observe_block_commits(self._blocks))
        context.add_cleanup(self.server.observe_instance_removals(self._removed))
        context.add_cleanup(self.server.provide_block_entities(self))
        context.on(PlayerPositionEvent, self._observe, priority=25)
        context.on(PlayerViewEvent, self._observe, priority=25)

    def _clear(self):
        self._unhook()
        self._gates.clear()
        self._columns.clear()
        self._pairs = 0
        self.server = None

    def _owns(self, world):
        return (self.server is not None and self.server.instances.get(world.name) is world
                and world.encoder.dimension == 'minecraft:the_end')

    def _add(self, world, pos, target):
        if not self._gates:
            self.server._gateway_contacts = self
        self._gates[world, pos] = _Gate(self.clock(), target)
        self._columns.setdefault((world, pos[0]//16, pos[2]//16), set()).add(pos)

    def _forget(self, world, pos):
        gate = self._gates.get((world, pos))
        if gate is None:
            return
        self._pairs -= 1
        for cell in (pos, gate.target):
            if cell is None:
                continue
            del self._gates[world, cell]
            key = world, cell[0]//16, cell[2]//16
            self._columns[key].remove(cell)
            if not self._columns[key]:
                del self._columns[key]

        if not self._gates:
            self._unhook()
        elif self._pending:
            for identity, (_, entity, _, pending_gate, _) in tuple(self._pending.items()):
                if entity.instance is world and (pending_gate is gate or pending_gate.target == pos):
                    self._dequeue(identity)

    def _removed(self, world):
        for owner, pos in tuple(self._gates):
            if owner is world:
                self._forget(world, pos)

    def _blocks(self, world, changes, reset):
        if not self._gates or not self._owns(world):
            return
        if changes is not None:
            for x, y, z, state in changes:
                if state != self.state:
                    self._forget(world, (x, y, z))
        elif reset is None:
            self._removed(world)
        else:
            for pos in tuple(self._columns.get((world, *reset), ())):
                self._forget(world, pos)

    def block_entity_at(self, world, position):
        gate = self._gates.get((world, position))
        if gate is not None:
            return gateway_data(position, max(0, int((self.clock()-gate.created)*20)), gate.target)

    def chunk_block_entities(self, world, cx, cz):
        for pos in self._columns.get((world, cx, cz), ()):
            yield self.block_entity_at(world, pos)

    def nearest(self, world, x, z):
        return min((pos for owner, pos in self._gates if owner is world),
                   key=lambda p: (p[0]-x)**2 + (p[2]-z)**2, default=None)

    def _place(self, world, *centers):
        changes, expected = {}, {}
        enc = world.encoder
        limits = bounds(world)
        for center in centers:
            if len(center) != 3 or any(type(v) is not int for v in center):
                raise ValueError('integer gateway center required')
            for x, y, z, state in frame(center, self.state, self.bedrock):
                pos = x, y, z
                if (pos in expected or not enc.min_y <= y < enc.min_y+enc.height
                        or not inside(limits, x+.5, z+.5)):
                    return None
                previous = world.get_block(*pos)
                if previous not in AIR_STATES:
                    return None
                expected[pos] = previous
                if state:
                    changes[pos] = state
        try:
            if world.set_blocks(((*p, s, False) for p, s in changes.items()), expected=expected):
                return changes, expected
        except MemoryError:
            return None

    async def _event(self, world, pos, packet):
        for player in tuple(world.players):
            if (player.instance is world and player.has_chunk(pos[0]//16, pos[2]//16)
                    and not player.connection.closing):
                try:
                    async with asyncio.timeout(.25):
                        await player.connection.send(packet)
                except (OSError, TimeoutError):
                    await player.connection.close()

    async def _publish(self, world, plan, *centers):
        changes, expected = plan
        events = self.server.events
        if events.has(BlocksChangedEvent):
            await events.emit(BlocksChangedEvent(world, tuple((p, expected[p], s) for p, s in changes.items())))
        if not self._owns(world):
            return
        await broadcast_changes(world, {p:s for p,s in changes.items() if world.get_block(*p)==s}, previous=expected)
        for pos in centers:
            if (world, pos) in self._gates:
                await world.publish_block_entity(pos)
                await self._event(world, pos, LevelEvent(3000, pos, 0))

    async def open_pair(self, world, first, second):
        """Atomically install two linked frames in empty space in an End world."""
        if not self._owns(world) or self._pairs >= self.max_pairs:
            return False
        a, b = tuple(first), tuple(second)
        plan = self._place(world, a, b)
        if plan is None:
            return False
        self._pairs += 1
        self._add(world, a, b)
        self._add(world, b, a)
        await self._publish(world, plan, a, b)
        return (world, a) in self._gates

    async def spawn_next(self, world):
        """Unlock one free ring site. Reserve capacity for its future return gate."""
        if not self._owns(world) or self._pairs >= self.max_pairs or not isinstance(world.generator, EndGenerator):
            return None
        for pos in gateway_ring(world.generator._gateway_seed):
            if (world, pos) in self._gates:
                continue
            plan = self._place(world, pos)
            if plan is not None:
                self._pairs += 1
                self._add(world, pos, None)
                await self._publish(world, plan, pos)
                return pos if (world, pos) in self._gates else None

    def ready(self, world, pos):
        gate = self._gates.get((world, pos))
        return gate is not None and not gate.busy and self.clock() >= gate.cooldown

    def pearl_contact(self, world, start, velocity, limit):
        """Return the first ready gateway on the visible part of a pearl's flight."""
        if not self._columns:
            return None
        from ..world.block_ray import BlockRay
        x, _, z = start
        ex, ez = x + velocity[0]*limit, z + velocity[2]*limit
        nearest = None
        for cx in range(floor(min(x, ex))//16, floor(max(x, ex))//16+1):
            for cz in range(floor(min(z, ez))//16, floor(max(z, ez))//16+1):
                for pos in self._columns.get((world, cx, cz), ()):
                    if self.ready(world, pos):
                        hit = BlockRay._ray_box(start, velocity, pos, (0., 0., 0., 1., 1., 1.), limit)
                        if hit is not None and (nearest is None or (hit[0], pos) < nearest):
                            nearest = hit[0], pos
        return nearest

    async def destination(self, world, pos, guard, *, size=None):
        if not self.ready(world, pos) or not guard():
            return None
        gate = self._gates[world, pos]
        gate.busy = True
        try:
            if gate.target is None:
                for target in outer_sites(world.generator, pos):
                    plan = self._place(world, target)
                    if plan is not None:
                        gate.target = target
                        self._add(world, target, pos)
                        await self._publish(world, plan, target)
                        if self._gates.get((world, pos)) is not gate:
                            return None
                        await world.publish_block_entity(pos)
                        break
                else:
                    return None
            if self._gates.get((world, pos)) is not gate or not guard():
                return None
            revision = world._edit_revision
            limits = bounds(world)
            point = landing(world, gate.target, self.bedrock, limits, size)
            if point is None:
                return None
            gate.cooldown = self.clock() + 40/20
            await self._event(world, pos, BlockAction(pos, 1, 0, GATEWAY_BLOCK))
            if self._gates.get((world, pos)) is gate and guard():
                current = bounds(world)
                if world._edit_revision != revision or current != limits:
                    return landing(world, gate.target, self.bedrock, current, size)
                return point
        finally:
            gate.busy = False

    def _unhook(self):
        if self.server is not None and getattr(self.server, '_gateway_contacts', None) is self:
            del self.server._gateway_contacts
        self._pending.clear()
        self._cooldowns.clear()

    def _overlap(self, world, x, y, z, radius, height):
        # Only the columns touched by the actual bounding box, including chunk seams.
        for cx in range(floor(x-radius)//16, floor(x+radius)//16+1):
            for cz in range(floor(z-radius)//16, floor(z+radius)//16+1):
                for pos in self._columns.get((world, cx, cz), ()):
                    a, b, c = pos
                    if (a-radius < x < a+1+radius and b-height < y < b+1 and c-radius < z < c+1+radius):
                        return pos

    def _dequeue(self, identity):
        pending = self._pending.pop(identity, None)
        if pending is not None:
            pending[3].waiting -= 1

    def forget(self, entity):
        self._dequeue(entity.entity_id)
        self._cooldowns.pop(entity.entity_id, None)

    def notice(self, owner, entity, x, y, z, width, height):
        """Record only actual contacts. The owner's next publication drains them."""
        world = entity.instance
        if world.encoder.dimension != 'minecraft:the_end':
            return False
        identity = entity.entity_id
        pos = self._overlap(world, x, y, z, width/2, height)
        if identity in self._pending:
            self._dequeue(identity)
        if pos is None or not self.ready(world, pos):
            return False
        gate = self._gates[world, pos]
        # One contender and one fallback per endpoint. A crowd cannot fill
        # the contact budget of unrelated gates in this or another world.
        if gate.waiting >= 2 or not owner._gateway_eligible(entity):
            return False
        now = self.clock()
        if self._cooldowns.get(identity, 0.) > now:
            # Entity.setAsInsidePortal resets the entity's delay on renewed contact.
            vehicles = getattr(self.server, '_vehicles', None)
            short_delay = owner is vehicles or (vehicles is not None and entity in vehicles._living_riders)
            self._delay(identity, now, short_delay)
            return False
        self._pending[identity] = owner, entity, pos, gate, (width, height)
        gate.waiting += 1
        return True

    def _delay(self, identity, now, short_delay):
        # Entity.getDimensionChangingDelay() in Java 26.1. Retain IDs only.
        delays = self._cooldowns
        delays.pop(identity, None)
        while delays and (len(delays) >= max(64, self.max_pairs*16) or next(iter(delays.values())) <= now):
            delays.popitem(last=False)
        delays[identity] = now + (10 if short_delay else 300)/20

    async def flush(self, owner, instance=None, *, only=None):
        if not self._pending:
            return
        moved = False
        entries = tuple(self._pending.items()) if only is None else ((only, self._pending[only]),)
        for identity, entry in entries:
            service, entity, pos, gate, size = entry
            world = entity.instance
            if service is not owner or (instance is not None and instance is not world):
                continue
            if self._pending.get(identity) is not entry:
                continue
            self._dequeue(identity)
            if not self.ready(world, pos):
                continue
            vehicles = getattr(self.server, '_vehicles', None)
            riders = vehicles.gateway_riders(entity) if vehicles is not None else ()
            if riders is None:
                continue
            # Reserve standing room for the riders above the mount.
            clearance = (size[0], size[1]+1.8) if riders else size

            def current():
                active = getattr(self.server, '_vehicles', None)
                if riders != (active.gateway_riders(entity) if active is not None else ()):
                    return False
                return (self._gates.get((world, pos)) is gate and entity.instance is world
                        and owner._gateway_eligible(entity) and owner._gateway_size(entity) == size
                        and self._overlap(world, *entity.position, size[0]/2, size[1]) == pos)

            point = await self.destination(world, pos, current, size=clearance)
            if point is not None:
                self._delay(identity, self.clock(), owner is vehicles or bool(riders))
                owner._gateway_move(entity, point)
                if riders:
                    await vehicles.move_gateway_riders(entity, riders, point)
                moved = True
        return moved

    def _contact(self, player, world):
        if (player.instance is not world or not player.can_interact or player.game_mode == 3
                or player._handler._pending_teleports):
            return None
        vehicles = getattr(self.server, '_vehicles', None)
        if vehicles is not None and player in vehicles._riders:
            return None
        pos = self._overlap(world, *player.position, .3, 1.8)
        if pos is not None and player.has_chunk(pos[0]//16, pos[2]//16):
            return pos

    async def _observe(self, event):
        if not self._gates:
            return
        player = event.player
        world = player.instance
        if world is None or not self._owns(world):
            return
        pos = self._contact(player, world)
        if pos is not None:
            point = await self.destination(world, pos, lambda: self._contact(player, world) == pos)
            if point is not None:
                await player._handler.teleport(*point, *player.rotation, preserve_velocity=True)
