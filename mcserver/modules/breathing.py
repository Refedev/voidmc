"""Opt-in player air, recovery and drowning using the native 26.1 rules."""
import asyncio
import math
import random

from ..deadlines import DeadlineQueue
from ..events import (
    PacketReceiveEvent, PlayerDeathEvent, PlayerEntityEvent, PlayerFlagsEvent,
    PlayerFlightEvent, PlayerJoinEvent, PlayerLeaveEvent, PlayerPositionEvent,
    PlayerRespawnedEvent, PlayerVitalsEvent, PlayerWorldResetEvent,
)
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.gameplay import PlayerInput
from ..protocol.packets.vitals import EntityStatus
from ..protocol.state import State
from ..world.breathing import DRAIN, REFILL, air_phase, breathing_data, decrease_air, head_water_surface
from ..world.fire import fluid_data


_TICK = .05


class _AirState:
    __slots__ = ('air', 'column', 'layer', 'surface', 'phase', 'epoch', 'crouching', 'flying', 'helmet')

    def __init__(self, air):
        self.air, self.phase = air, REFILL
        self.column = self.layer = self.surface = self.helmet = None
        self.epoch = -1
        self.crouching = self.flying = False


class BreathingModule:
    """Index eyes by column and schedule only air loss or incomplete recovery."""

    def __init__(self, vitals, *, inventory=None, effects=None, visibility=None,
                 max_players=1024, auto_tick=True, rng=None):
        if type(max_players) is not int or not 1 <= max_players <= 4096:
            raise ValueError('max_players must be 1..4096')
        self.vitals = vitals
        self.inventory = getattr(inventory, 'inventory_owner', inventory)
        self.effects, self.visibility = effects, visibility
        self.draw = random.random if rng is None else rng.random
        self.max_players = max_players
        # A retiring player can still own one of the four running callbacks.
        self.queue = DeadlineQueue(self._tick, capacity=max_players + 4, fanout=4,
                                   auto=auto_tick, clock=vitals.clock)
        self._players, self._columns = {}, {}
        self._active = False
        self.server = None
        self._detach_blocks = None

    def setup(self, context):
        providers = (self.vitals, self.inventory, self.effects, self.visibility)
        parents = tuple(provider._context for provider in providers if provider is not None)
        if (self._active or not self.queue.active or getattr(context.server, '_breathing_service', None) is not None
                or any(parent is None or parent._closed or parent.server is not context.server for parent in parents)
                or (self.effects is not None and self.effects.vitals is not self.vitals)):
            raise ValueError('install matching breathing providers first and use one policy per server')
        self.data = breathing_data()
        self.fluids = fluid_data()
        self.full, self.recovery, self.threshold, self.damage = self.data['air']
        self.meta_key, self.meta_type = self.data['metadata']
        self.respiration = (context.server.registries.index_of('minecraft:enchantment', 'minecraft:respiration')
                            if self.inventory is not None else None)
        self.server, self._active = context.server, True
        self.server._breathing_service = self
        context.add_cleanup(self._clear_service)
        context.add_async_cleanup(self.close)
        for parent in parents:
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        if self.visibility is not None:
            context.add_cleanup(self.visibility.add_spawn_packet_source(self.entity_packets))
        if self.effects is not None:
            context.add_cleanup(self.effects.observe_commits(self._watch))
        for event in (PlayerJoinEvent, PlayerPositionEvent, PlayerRespawnedEvent, PlayerVitalsEvent, PlayerFlagsEvent):
            context.on(event, self._on_change, priority=60)
        for event in (PlayerLeaveEvent, PlayerDeathEvent, PlayerWorldResetEvent):
            context.on(event, self._on_reset, priority=-65)
        context.on(PacketReceiveEvent, self._on_input, priority=-55)
        context.on(PlayerFlightEvent, self._on_flight, priority=60)

    def _clear_service(self):
        if getattr(self.server, '_breathing_service', None) is self:
            del self.server._breathing_service
        self.server = None
        self._active = False

    def _detach_observer(self):
        if self._detach_blocks is not None:
            self._detach_blocks()
            self._detach_blocks = None

    def air(self, player):
        state = self._players.get(player)
        return state.air if state is not None else breathing_data()['air'][0]

    def _packet(self, player, amount):
        return EntityMetadata(player.entity_id, ((self.meta_key, self.meta_type, amount),))

    def entity_packets(self, player):
        state = self._players.get(player)
        if self._active and state is not None and state.air != self.full:
            return (self._packet(player, state.air),)
        return ()

    def _index(self, player, column):
        occupants = self._columns.get(column)
        if occupants is None:
            self._columns[column] = player
        elif isinstance(occupants, set):
            occupants.add(player)
        else:
            self._columns[column] = {occupants, player}

    def _unindex(self, player, column):
        if column is None:
            return
        players = self._columns[column]
        if isinstance(players, set):
            players.remove(player)
            if len(players) == 1:
                self._columns[column] = next(iter(players))
        else:
            self._columns.pop(column)

    def _forget(self, player):
        state = self._players.pop(player, None)
        if state is not None:
            self._unindex(player, state.column)
            self.queue.discard(player)
            if not self._players:
                self._detach_observer()

    def _pose(self, player, state):
        sleep = getattr(self.server, '_sleep_service', None)
        if sleep is not None and sleep.sleeping_at(player) is not None:
            return 'sleeping'
        motion = getattr(self.server, '_player_motion', None)
        if motion is not None:
            moving = motion._states.get(player)
            if (moving is not None and moving.instance is player.instance
                    and moving.epoch == player.movement_epoch and not moving.flying):
                if moving.pose == 'swimming':
                    return 'swimming'
                if moving.pose == 'crouching':
                    return 'crouching'
        return 'crouching' if state.crouching and not state.flying else 'standing'

    def _sample(self, player, state, *, force=False):
        world = player.instance
        x, feet, z = player.position
        eye = feet + self.data['eye_heights'][self._pose(player, state)]
        x, y, z = math.floor(x), math.floor(eye), math.floor(z)
        column = state.column
        moved = column is None or column[0] is not world or column[1] != x or column[2] != z
        epoch = player.movement_epoch
        surface = state.surface
        if force or moved or state.layer != y or state.epoch != epoch:
            surface = head_water_surface(world, x, y, z, self.fluids, self.data['bubbles'])
        submerged = surface is not None and eye <= surface
        mask = 0
        if submerged and self.effects is not None:
            for index, effect in enumerate(self.data['effects']):
                if self.effects.level(player, effect):
                    mask |= 1 << index
        invulnerable = player.game_mode in (1, 3) or self.vitals.get(player).invulnerable
        if moved:
            self._unindex(player, state.column)
            column = (world, x, z)
            self._index(player, column)
            state.column = column
        state.layer, state.epoch, state.surface = y, epoch, surface
        state.phase = air_phase(submerged, mask, invulnerable)
        if state.phase != DRAIN:
            state.helmet = None

    def _schedule(self, player, state):
        if state.phase == DRAIN or (state.phase == REFILL and state.air < self.full):
            if player not in self.queue.pending:
                self.queue.set(player, self.vitals.clock() + _TICK)
        elif player in self.queue.pending:
            self.queue.discard(player)

    def _watch(self, player, *, force=False):
        if not self._active or player.connection.server is not self.server:
            return False
        if not self.vitals.can_act(player):
            self._forget(player)
            return False
        state = self._players.get(player)
        if state is None:
            if len(self._players) >= self.max_players:
                return False
            state = _AirState(self.full)
            self._sample(player, state, force=force)
            self._players[player] = state
            if self._detach_blocks is None:
                self._detach_blocks = self.server.observe_block_commits(self._on_blocks)
        else:
            self._sample(player, state, force=force)
        self._schedule(player, state)
        return True

    def refresh(self, player):
        """Track a late installation or resample an application-owned world change."""
        return self._watch(player, force=True)

    def _on_change(self, event):
        self._watch(event.player)

    def _on_reset(self, event):
        self._forget(event.player)

    def _on_input(self, event):
        connection = event.connection
        if (event.cancelled or connection.state is not State.PLAY or not connection.play_joined
                or not isinstance(event.packet, PlayerInput)):
            return
        player = connection.play.player
        state = self._players.get(player)
        if state is not None:
            crouching = bool(event.packet.inputs & 32)
            if crouching != state.crouching:
                state.crouching = crouching
                self._watch(player)

    def _on_flight(self, event):
        state = self._players.get(event.player)
        if state is not None:
            state.flying = event.flying
            self._watch(event.player)

    def _on_blocks(self, world, changes, reset):
        if changes is None:
            for player, state in tuple(self._players.items()):
                instance, x, z = state.column
                if instance is world and (reset is None or reset == (x // 16, z // 16)):
                    self.refresh(player)
            return
        for x, y, z, _ in changes:
            occupants = self._columns.get((world, x, z))
            if occupants is None:
                continue
            players = tuple(occupants) if isinstance(occupants, set) else (occupants,)
            for player in players:
                layer = self._players[player].layer
                if layer <= y <= layer + 1:
                    self.refresh(player)

    def _oxygen_bonus(self, player, state):
        inventory = self.inventory.inventories.get(player) if self.inventory is not None else None
        helmet = inventory.slots[5] if inventory is not None else None
        if helmet is None:
            state.helmet = None
            return 0
        if state.helmet is None or helmet is not state.helmet[0]:
            level = next((level for identity, level in helmet.enchantments if identity == self.respiration), 0)
            state.helmet = helmet, level
        return state.helmet[1]

    async def _publish(self, player, packets, guard):
        connection = player.connection
        for packet in packets:
            if not guard():
                return
            try:
                async with asyncio.timeout(self.vitals.write_timeout):
                    await connection._send_current(lambda: packet if guard() else None)
            except (ConnectionError, OSError, TimeoutError):
                await connection.close()
                return
        if guard() and self.server is not None and self.server.events.has(PlayerEntityEvent):
            await self.server.events.emit(PlayerEntityEvent(player, packets, self.vitals.write_timeout, guard))

    async def _tick(self, player):
        state = self._players.get(player)
        if state is None or not self.vitals.can_act(player):
            self._forget(player)
            return
        self._sample(player, state)
        before = amount = state.air
        if state.phase == DRAIN:
            amount = decrease_air(before, self._oxygen_bonus(player, state), self.draw)
        elif state.phase == REFILL:
            amount = min(self.full, before + self.recovery)
        drowned = state.phase == DRAIN and amount <= self.threshold
        state.air = amount = 0 if drowned else amount
        self._schedule(player, state)
        if amount == before and not drowned:
            return
        world, epoch = player.instance, player.movement_epoch

        def current():
            return (self._active and self._players.get(player) is state and state.air == amount
                    and self.vitals.can_act(player) and player.movement_epoch == epoch
                    and player.instance is world)

        if drowned:
            # Check the latest fluid and protection again after any awaited write
            # or damage hook. Air and bubbles still commit if damage is vetoed.
            def drowning():
                return (current() and state.phase == DRAIN and player.game_mode not in (1, 3)
                        and not self.vitals.get(player).invulnerable)

            await self._publish(player, (self._packet(player, amount),
                                EntityStatus(player.entity_id, self.data['drown_status'])), drowning)
            if drowning():
                await self.vitals.damage(player, self.damage, damage_type=self.data['damage_type'], guard=drowning)
        else:
            await self._publish(player, (self._packet(player, amount),), current)

    async def tick(self):
        """Run one simulation step for each due player when driven manually."""
        return await self.queue.step()

    async def close(self):
        self._active = False
        self._detach_observer()
        await self.queue.close()
        for player, state in tuple(self._players.items()):
            if state.air == self.full:
                continue
            state.air = self.full
            world, epoch = player.instance, player.movement_epoch

            def current():
                return (self.vitals.can_act(player) and player.instance is world
                        and player.movement_epoch == epoch)

            await self._publish(player, (self._packet(player, self.full),), current)
        self._players.clear()
        self._columns.clear()
