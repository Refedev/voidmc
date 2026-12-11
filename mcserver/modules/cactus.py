"""Opt-in cactus support collapse and contact damage for players & living entities."""
from __future__ import annotations

import asyncio
import math
import time

from ..deadlines import DeadlineQueue
from ..events import (
    BlocksChangedEvent,
    EntityDeathEvent,
    PlayerDeathEvent,
    PlayerJoinEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..protocol.packets.gameplay import ItemStack, LevelEvent
from .block_interaction import broadcast_block_packet, broadcast_changes
from .block_rules import FACES, offset

_VALID_BASES = frozenset(("cactus", "sand", "red_sand", "suspicious_sand"))


class CactusModule:
    """Break unsupported cacti (cascading upward) and deal contact damage."""

    def __init__(
        self,
        *,
        items=None,
        vitals=None,
        entities=None,
        max_pending: int = 1024,
        auto_tick: bool = True,
        clock=time.monotonic,
    ) -> None:
        self.items = items
        self.vitals = vitals
        self.entities = entities
        self.clock = clock
        self.support_queue = DeadlineQueue(
            self._check_support, capacity=max_pending, fanout=8, auto=auto_tick, clock=clock
        )
        self.damage_queue = DeadlineQueue(
            self._check_contact, capacity=max_pending, fanout=8, auto=auto_tick, clock=clock
        )
        self._context = None
        self._active = False
        self.interactions = None
        self.cactus = None
        self.cactus_item_id = 0

    def setup(self, context) -> None:
        server = context.server
        if self._active or server.has_service("cactus"):
            raise ValueError("only one cactus module may be installed")
        self._context = context
        self._active = True
        self.interactions = interaction_data()
        self.cactus = self.interactions.by_name["cactus"]
        self.cactus_item_id = game_data().item_id("cactus")
        context.provide("cactus", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)

        if self.entities is not None:
            self.entities._cactus_service = self
            context.add_cleanup(self.entities.observe_removals(self._on_entity_removed))
            context.on(EntityDeathEvent, lambda e: self.damage_queue.discard(("entity", e.entity)))

        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(PlayerPositionEvent, self._on_player_moved)
        context.on(PlayerJoinEvent, self._on_player_moved)
        context.on(PlayerLeaveEvent, lambda e: self.damage_queue.discard(("player", e.player)))
        context.on(PlayerDeathEvent, lambda e: self.damage_queue.discard(("player", e.player)))
        context.on(PlayerWorldResetEvent, lambda e: self.damage_queue.discard(("player", e.player)))

    def _clear(self) -> None:
        self._active = False
        if self.entities is not None and getattr(self.entities, "_cactus_service", None) is self:
            delattr(self.entities, "_cactus_service")
        self._context = None

    def _is_cactus(self, state: int) -> bool:
        return self.cactus.minimum <= state <= self.cactus.maximum

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.support_queue.pending):
            if key[0] is instance:
                self.support_queue.discard(key)
        for key in tuple(self.damage_queue.pending):
            actor = key[1]
            if getattr(actor, "instance", None) is instance:
                self.damage_queue.discard(key)

    def _on_entity_removed(self, entity) -> None:
        self.damage_queue.discard(("entity", entity))

    def _supported(self, instance, pos: tuple[int, int, int]) -> bool:
        x, y, z = pos
        e = instance.encoder
        if not (abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height):
            return False
        state = instance.get_block(x, y, z)
        if not self._is_cactus(state):
            return True
        if y - 1 < e.min_y:
            return False
        below = instance.get_block(x, y - 1, z)
        if self.interactions.block(below).name not in _VALID_BASES:
            return False
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, nz = x + dx, z + dz
            if abs(nx) >= 30_000_000 or abs(nz) >= 30_000_000:
                return False
            neighbor = instance.get_block(nx, y, nz)
            if any(self.interactions.boxes(neighbor)) or self.interactions.block(neighbor).name == "lava":
                return False
        return True

    def on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        instance = event.instance
        now = self.clock()
        checked = set()
        placed_cactus = False
        for changed, _, new_state in event.changes:
            if self._is_cactus(new_state):
                placed_cactus = True
            for cand in (changed, *(offset(changed, d) for d in FACES)):
                if cand in checked:
                    continue
                checked.add(cand)
                x, y, z = cand
                e = instance.encoder
                if not (abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height):
                    continue
                if self._is_cactus(instance.get_block(x, y, z)) and not self._supported(instance, cand):
                    key = (instance, cand)
                    if key not in self.support_queue.pending:
                        self.support_queue.set(key, now + 0.05)
        if placed_cactus:
            if self.vitals is not None and self.vitals._active:
                for player in tuple(instance.players):
                    if player.game_mode in (1, 3) or not self.vitals.can_act(player):
                        continue
                    if self._player_touches_cactus(player):
                        key = ("player", player)
                        if key not in self.damage_queue.pending:
                            try:
                                self.damage_queue.set(key, now)
                            except RuntimeError:
                                pass
            if self.entities is not None and self.entities._active:
                for entity in tuple(self.entities.entities):
                    if entity.instance is instance and not entity.dead:
                        self.notify_entity_moved(entity)

    async def _check_support(self, key: tuple[object, tuple[int, int, int]]) -> None:
        if not self._active or self._context is None:
            return
        instance, pos = key
        if self._context.server.instances.get(instance.name) is not instance:
            return
        x, y, z = pos
        e = instance.encoder
        if not (abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height):
            return
        old_state = instance.get_block(x, y, z)
        if not self._is_cactus(old_state) or self._supported(instance, pos):
            return
        instance.set_block(x, y, z, 0)
        events = self._context.server.events
        if events.has(BlocksChangedEvent):
            await events.emit(BlocksChangedEvent(instance, ((pos, old_state, 0),)))
        await broadcast_changes(instance, {pos: 0}, previous={pos: old_state})
        await broadcast_block_packet(instance, pos, LevelEvent(2001, pos, old_state))

        if self.items is not None and self.items._active and world_game_rule(instance, "block_drops", True):
            center = (x + 0.5, y + 0.5, z + 0.5)
            try:
                with self.items.reserve(instance, ((ItemStack(self.cactus_item_id, 1), center, (0.0, 0.15, 0.0)),)) as batch:
                    batch.commit()
                    await batch.publish()
            except (MemoryError, RuntimeError, ValueError):
                pass

    def _touches_cactus(self, instance, x: float, y: float, z: float, width: float, height: float, cache=None) -> bool:
        e = instance.encoder
        half = width / 2.0
        h = max(0.1, height)
        min_x = math.floor(x - half)
        max_x = math.floor(x + half)
        min_y = max(e.min_y, math.floor(y))
        max_y = min(e.min_y + e.height - 1, math.floor(y + h - 0.01))
        min_z = math.floor(z - half)
        max_z = math.floor(z + half)
        for by in range(min_y, max_y + 1):
            for bx in range(min_x, max_x + 1):
                for bz in range(min_z, max_z + 1):
                    if abs(bx) < 30_000_000 and abs(bz) < 30_000_000:
                        if cache is not None:
                            key = (instance, bx, by, bz)
                            st = cache.get(key)
                            if st is None:
                                st = instance.get_block(bx, by, bz)
                                if len(cache) < 8192:
                                    cache[key] = st
                        else:
                            st = instance.get_block(bx, by, bz)
                        if self._is_cactus(st):
                            if (
                                x + half > bx + 0.05
                                and x - half < bx + 0.95
                                and y + h > by
                                and y < by + 0.96
                                and z + half > bz + 0.05
                                and z - half < bz + 0.95
                            ):
                                return True
        return False

    def _player_touches_cactus(self, player) -> bool:
        if player.instance is None:
            return False
        x, y, z = player.position
        return self._touches_cactus(player.instance, x, y, z, 0.6, 1.8)

    def _entity_touches_cactus(self, entity, cache=None) -> bool:
        if entity.instance is None:
            return False
        x, y, z = entity.position
        return self._touches_cactus(entity.instance, x, y, z, entity.width, entity.height, cache=cache)

    async def _on_player_moved(self, event) -> None:
        if not self._active or self.vitals is None or not self.vitals._active:
            return
        player = event.player
        if player.game_mode in (1, 3) or not self.vitals.can_act(player):
            self.damage_queue.discard(("player", player))
            return
        if self._player_touches_cactus(player):
            key = ("player", player)
            if key not in self.damage_queue.pending:
                await self.vitals.damage(player, 1.0, damage_type="minecraft:cactus")
                if self._active and self.vitals.can_act(player) and self._player_touches_cactus(player):
                    self.damage_queue.set(key, self.clock() + 0.5)
        else:
            self.damage_queue.discard(("player", player))

    def notify_entity_moved(self, entity, *, cache=None) -> None:
        if not self._active or self.entities is None or not self.entities._active:
            return
        if entity.dead or not self.entities.contains(entity):
            self.damage_queue.discard(("entity", entity))
            return
        if self._entity_touches_cactus(entity, cache=cache):
            key = ("entity", entity)
            if key not in self.damage_queue.pending:
                try:
                    self.damage_queue.set(key, self.clock())
                except RuntimeError:
                    pass
        else:
            self.damage_queue.discard(("entity", entity))

    async def _check_contact(self, key: tuple[str, object]) -> None:
        if not self._active:
            return
        kind, actor = key
        if kind == "player":
            if (
                self.vitals is None
                or not self.vitals._active
                or not self.vitals.can_act(actor)
                or actor.game_mode in (1, 3)
                or not self._player_touches_cactus(actor)
            ):
                return
            await self.vitals.damage(actor, 1.0, damage_type="minecraft:cactus")
            if self._active and self.vitals.can_act(actor) and self._player_touches_cactus(actor):
                self.damage_queue.set(key, self.clock() + 0.5)
        elif kind == "entity":
            if (
                self.entities is None
                or not self.entities._active
                or not self.entities.contains(actor)
                or actor.dead
                or not self._entity_touches_cactus(actor)
            ):
                return
            await self.entities.damage(actor, 1.0, damage_type="minecraft:cactus")
            if self._active and self.entities.contains(actor) and not actor.dead and self._entity_touches_cactus(actor):
                self.damage_queue.set(key, self.clock() + 0.5)

    async def close(self) -> None:
        self._active = False
        await self.support_queue.close()
        await self.damage_queue.close()
