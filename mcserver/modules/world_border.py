"""Optional per-instance world borders, with damage only for exposed players."""
import asyncio
from dataclasses import dataclass, replace
from itertools import batched
import math
import time

from ..deadlines import DeadlineQueue
from ..events import (BlockInteractEvent, InventoryPacketEvent, PlayerJoinEvent, PlayerLeaveEvent,
                      PlayerMotionEvent, PlayerPositionEvent, PlayerRespawnedEvent, PlayerWorldResetEvent)
from ..protocol.packets.gameplay import BlockAck, PlayerDigging, UseItemOn
from ..protocol.packets.world_border import (InitializeWorldBorder, LerpWorldBorderSize,
    SetWorldBorderCenter, SetWorldBorderSize, SetWorldBorderWarningDelay, SetWorldBorderWarningDistance)
from ..world.border import (BorderState, DEFAULT_BORDER, MAX_BORDER_COORDINATE, MAX_TRANSITION_TICKS,
    PLAYER_HALF_WIDTH, TICKS_PER_SECOND, clip_body, contains_block, distance_to_border)


_WIRE_FIELDS = ('center', 'diameter', 'warning_blocks', 'warning_ticks')
_DAMAGE_TYPE = 'minecraft:outside_border'


@dataclass(slots=True)
class _BlockBoundsCheck:
    module: 'WorldBorderModule'
    player: object
    positions: tuple

    def valid(self):
        return self.module._allows_blocks(self.player, self.positions)

    def abort(self):
        pass

    def commit(self):
        pass

    async def publish(self):
        pass


class WorldBorderModule:
    """Configure a border on selected instances. Vitals are an optional integration."""

    def __init__(self, vitals=None, *, max_instances=64, auto=True, clock=time.monotonic):
        if type(max_instances) is not int or not 1 <= max_instances <= 1024:
            raise ValueError('max_instances must be 1..1024')
        self.vitals = vitals
        self.max_instances = max_instances
        self.clock, self.auto = clock, auto
        self.server = None
        self._active = False
        self._borders = {}
        self._damage = None

    def setup(self, context):
        server = context.server
        if self.server is not None or hasattr(server, '_world_border'):
            raise ValueError('only one world border module may be installed')
        if self.vitals is not None and self.vitals.server is not server:
            raise ValueError('install vitals on this server before the world border')
        self.server, self._active = server, True
        server._world_border = self
        context.add_cleanup(self._release)
        context.add_cleanup(server.observe_instance_removals(self._remove_world))
        context.add_async_cleanup(self.close)
        context.on(PlayerJoinEvent, self._on_join)
        context.on(PlayerWorldResetEvent, self._on_reset)
        context.on(PlayerMotionEvent, self._on_motion, priority=90)
        context.on(InventoryPacketEvent, self._on_inventory, priority=-200)
        context.on(BlockInteractEvent, self._on_interact, priority=100)
        if self.vitals is not None:
            self._damage = DeadlineQueue(self._hit, capacity=min(server.cfg.max_players, 16384),
                                         clock=self.clock, auto=self.auto)
            context.on(PlayerPositionEvent, self._on_position)
            context.on(PlayerRespawnedEvent, self._on_position)
            context.on(PlayerLeaveEvent, self._on_leave)

    def _release(self):
        del self.server._world_border
        self.server = None
        self._active = False
        self._borders.clear()
        self._damage = None

    def _remove_world(self, world):
        self._borders.pop(world, None)
        if not self._borders:
            self._borders.clear()

    def _owned(self, world):
        if not self._active or self.server.instances.get(world.name) is not world:
            raise ValueError('instance does not belong to this world border module')

    def _tick(self):
        return math.floor(self.clock() * TICKS_PER_SECOND)

    def settings(self, world):
        """Return the immutable configured target settings, or the vanilla defaults."""
        self._owned(world)
        return self._borders.get(world, DEFAULT_BORDER).settings

    def size(self, world):
        """Return the current diameter and remaining transition ticks."""
        self._owned(world)
        border, tick = self._borders.get(world, DEFAULT_BORDER), self._tick()
        return border.size_at(tick), border.remaining_ticks(tick)

    def bounds(self, world):
        """Return (min_x, max_x, min_z, max_z) for current server-side geometry."""
        self._owned(world)
        return self._borders.get(world, DEFAULT_BORDER).bounds_at(self._tick())

    async def configure(self, world, *, duration_ticks=0, **changes):
        """Atomically configure an instance, then send its current state to viewers."""
        self._owned(world)
        if (type(duration_ticks) is not int or not 0 <= duration_ticks <= MAX_TRANSITION_TICKS
                or (duration_ticks and 'diameter' not in changes)):
            raise ValueError('a valid transition duration requires a target diameter')
        previous = self._borders.get(world)
        before = previous or DEFAULT_BORDER
        settings = replace(before.settings, **changes)
        tick = self._tick()
        diameter = before.size_at(tick)
        resize = 'diameter' in changes and (settings.diameter != diameter or before.remaining_ticks(tick))
        if previous is not None and not resize and settings == before.settings:
            return False
        if previous is None and len(self._borders) >= self.max_instances:
            raise MemoryError('world border instance limit reached')
        if resize:
            duration = duration_ticks if diameter != settings.diameter else 0
            state = BorderState(settings, diameter, tick, duration)
        else:
            state = replace(before, settings=settings)
        self._borders[world] = state
        wire = tuple(field for field in _WIRE_FIELDS if getattr(before.settings, field) != getattr(settings, field)
                     or (field == 'diameter' and resize))
        self._refresh_world_damage(world)
        if previous is None or wire:
            field = wire[0] if previous is not None and len(wire) == 1 else None
            await self._broadcast(world, field)
        return True

    async def clear(self, world):
        """Release the world's border and show vanilla defaults to current players."""
        self._owned(world)
        if world not in self._borders:
            return False
        self._remove_world(world)
        self._refresh_world_damage(world)
        await self._broadcast(world, None)
        return True

    def _packet(self, world, field):
        border = self._borders.get(world, DEFAULT_BORDER) if self._active else DEFAULT_BORDER
        settings = border.settings
        if field == 'center':
            return SetWorldBorderCenter(settings.center)
        if field == 'warning_blocks':
            return SetWorldBorderWarningDistance(settings.warning_blocks)
        if field == 'warning_ticks':
            return SetWorldBorderWarningDelay(settings.warning_ticks)
        tick = self._tick()
        remaining = border.remaining_ticks(tick)
        diameter = border.size_at(tick)
        if field == 'diameter':
            if remaining:
                return LerpWorldBorderSize(diameter, settings.diameter, remaining)
            return SetWorldBorderSize(diameter)
        return InitializeWorldBorder(settings.center, diameter, settings.diameter, remaining,
                                     MAX_BORDER_COORDINATE, settings.warning_blocks, settings.warning_ticks)

    async def _send(self, player, world, field):
        server, connection = self.server, player.connection
        if server is None or connection.server is not server:
            return

        def latest():
            if self.server is server and connection.play_joined and player.instance is world:
                return self._packet(world, field)
            return None

        try:
            await connection._send_current(latest)
        except (OSError, TimeoutError):
            await connection.close()

    async def _broadcast(self, world, field):
        for group in batched(tuple(world.players), 16):
            await asyncio.gather(*(self._send(player, world, field) for player in group))

    async def _on_join(self, event):
        player = event.player
        world = player.instance
        if self._active and world in self._borders:
            await self._send(player, world, None)
            self._schedule_damage(player)

    async def _on_reset(self, event):
        player = event.player
        world = player.instance
        if self._damage is not None:
            self._damage.discard(player)
        if self._active and world in self._borders:
            await self._send(player, world, None)

    def _border_for(self, player):
        return self._borders.get(player.instance) if self._active else None

    def _on_motion(self, event):
        if event.cancelled or event.player.game_mode == 3:
            return
        border = self._border_for(event.player)
        if border is None or event.previous == event.position:
            return
        point = clip_body(border.bounds_at(self._tick()), event.previous, event.position, PLAYER_HALF_WIDTH)
        if point != event.position:
            event.position = point
            event.preserve_movement = True

    def _allows_blocks(self, player, positions):
        border = self._border_for(player)
        if border is None:
            return True
        bounds = border.bounds_at(self._tick())
        return all(contains_block(bounds, position) for position in positions)

    def _on_inventory(self, event):
        packet = event.packet
        if (event.handled or not (isinstance(packet, UseItemOn) or
                isinstance(packet, PlayerDigging) and packet.status in (0, 1, 2))):
            return
        player = event.player
        if not player.can_interact or self._allows_blocks(player, (packet.location,)):
            return
        event.handled = True
        if packet.sequence >= 0:
            return player.connection.send(BlockAck(packet.sequence))

    def _on_interact(self, event):
        if event.cancelled or self._border_for(event.player) is None:
            return
        positions = (event.position, *(position for position, _, _ in event.changes))
        check = _BlockBoundsCheck(self, event.player, positions)
        if check.valid():
            event.add_effect(check)
        else:
            event.cancelled = True

    def _on_position(self, event):
        self._schedule_damage(event.player)

    def _on_leave(self, event):
        if self._damage is not None:
            self._damage.discard(event.player)

    def _refresh_world_damage(self, world):
        if self._damage is not None:
            for player in world.players:
                self._schedule_damage(player)

    def _damage_border(self, player):
        border = self._border_for(player)
        if (border is None or not border.settings.damage_per_block or player.game_mode in (1, 3)
                or not self.vitals.can_act(player)):
            return None
        return border

    @staticmethod
    def _excess(border, tick, position):
        x, _, z = position
        return -distance_to_border(border.bounds_at(tick), x, z) - border.settings.damage_buffer

    def _schedule_damage(self, player, *, after_hit=False):
        queue = self._damage
        if queue is None or not queue.active:
            return
        border = self._damage_border(player)
        due = None
        if border is not None:
            tick = self._tick()
            position = player.position
            if self._excess(border, tick, position) > 0:
                due = tick + 1
                pending = queue.pending.get(player)
                if not after_hit and pending is not None and pending[0] <= due / TICKS_PER_SECOND:
                    return
            else:
                due = border.first_damage_tick(tick, position[0], position[2])
        if due is None:
            if player in queue.pending:
                queue.discard(player)
            return
        try:
            queue.set(player, due / TICKS_PER_SECOND)
        except MemoryError:
            # Connection admission and this queue share the same normal player limit.
            return

    async def _hit(self, player):
        try:
            border = self._damage_border(player)
            if border is None:
                return
            tick = self._tick()
            position = player.position
            excess = self._excess(border, tick, position)
            if excess <= 0:
                return
            amount = max(1, math.floor(min(1_000_000, excess * border.settings.damage_per_block)))

            def current():
                return (self._damage_border(player) is border and player.position == position
                        and self._excess(border, self._tick(), position) > 0)

            await self.vitals.damage(player, amount, damage_type=_DAMAGE_TYPE, guard=current)
        finally:
            self._schedule_damage(player, after_hit=True)

    async def step(self):
        """Run due damage work manually when automatic deadlines are disabled."""
        return 0 if self._damage is None else await self._damage.step()

    async def close(self):
        self._active = False
        if self._damage is not None:
            await self._damage.close()
        if not self.server._closing:
            for world in tuple(self._borders):
                await self._broadcast(world, None)
