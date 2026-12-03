"""Opt-in gravity / falling blocks (sand, gravel, concrete powder, anvils, dragon egg)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import time
import uuid as uuid_lib

from ..deadlines import DeadlineQueue
from ..events import BlocksChangedEvent, PlayerLeaveEvent, PlayerWorldResetEvent
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..protocol.packets.entities import EntityPositionSync, EntityVelocity, RemoveEntities, SpawnEntity
from ..protocol.packets.gameplay import ItemStack
from .block_interaction import broadcast_changes

FALLING_BLOCK_ENTITY_TYPE = 51

_BASE_GRAVITY_BLOCKS = frozenset((
    "sand",
    "red_sand",
    "gravel",
    "suspicious_sand",
    "suspicious_gravel",
    "anvil",
    "chipped_anvil",
    "damaged_anvil",
    "dragon_egg",
))
_ANVIL_BLOCKS = frozenset(("anvil", "chipped_anvil", "damaged_anvil"))
_REPLACEABLE_LANDING = frozenset((
    "air",
    "cave_air",
    "void_air",
    "water",
    "lava",
    "fire",
    "soul_fire",
    "short_grass",
    "tall_grass",
    "fern",
    "large_fern",
    "dead_bush",
    "seagrass",
    "tall_seagrass",
    "snow",
))


@dataclass(slots=True)
class _FallingBlock:
    entity_id: int
    uuid: uuid_lib.UUID
    instance: object
    state: int
    block_name: str
    bx: int
    bz: int
    x: float
    y: float
    z: float
    start_y: float
    vy: float = 0.0
    viewers: set = field(default_factory=set)


class FallingBlocksModule:
    """Simulates falling blocks lazily: zero worker tasks when nothing is falling."""

    def __init__(
        self,
        *,
        items=None,
        vitals=None,
        entities=None,
        max_falling: int = 128,
        max_pending: int = 1024,
        auto_tick: bool = True,
        clock=time.monotonic,
        write_timeout: float = 0.25,
    ) -> None:
        self.items = items
        self.vitals = vitals
        self.entities = entities
        self.max_falling = max_falling
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.write_timeout = float(write_timeout)

        self.check_queue = DeadlineQueue(
            self._start_fall, capacity=max_pending, fanout=16, auto=auto_tick, clock=clock
        )
        self._falling: dict[int, _FallingBlock] = {}
        self._worker = None
        self._active = False
        self._context = None
        self.interactions = None
        self.gdata = None
        self._gravity_blocks: frozenset[str] = _BASE_GRAVITY_BLOCKS
        self._concrete_map: dict[str, int] = {}

    def setup(self, context) -> None:
        server = context.server
        if self._active or server.has_service("falling_blocks"):
            raise ValueError("only one falling blocks module may be installed")
        self._context = context
        self._active = True
        self.interactions = interaction_data()
        self.gdata = game_data()

        powders = []
        concrete_map = {}
        for name in self.interactions.by_name:
            if name.endswith("_concrete_powder"):
                powders.append(name)
                solid_name = name.removesuffix("_powder")
                solid = self.interactions.by_name.get(solid_name)
                if solid is not None:
                    concrete_map[name] = solid.default
        self._gravity_blocks = _BASE_GRAVITY_BLOCKS | frozenset(powders)
        self._concrete_map = concrete_map

        context.provide("falling_blocks", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(PlayerLeaveEvent, self._on_player_gone)
        context.on(PlayerWorldResetEvent, self._on_player_gone)

    def _clear(self) -> None:
        self._active = False
        self._falling.clear()
        self._context = None

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.check_queue.pending):
            if key[0] is instance:
                self.check_queue.discard(key)
        for eid, fb in tuple(self._falling.items()):
            if fb.instance is instance:
                self._falling.pop(eid, None)

    def _on_player_gone(self, event) -> None:
        player = event.player
        for fb in self._falling.values():
            fb.viewers.discard(player)

    def _can_fall_through(self, state: int) -> bool:
        return state == 0 or not any(self.interactions.boxes(state))

    def _is_replaceable_landing(self, state: int) -> bool:
        if state == 0:
            return True
        return self.interactions.block(state).name in _REPLACEABLE_LANDING

    def on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        instance = event.instance
        e = instance.encoder
        now = self.clock()
        seen = set()
        for changed, _, _ in event.changes:
            x, y, z = changed
            for cand in ((x, y, z), (x, y + 1, z)):
                if cand in seen:
                    continue
                seen.add(cand)
                cx, cy, cz = cand
                if not (abs(cx) < 30_000_000 and abs(cz) < 30_000_000 and e.min_y < cy < e.min_y + e.height):
                    continue
                state = instance.get_block(cx, cy, cz)
                if state == 0:
                    continue
                if self.interactions.block(state).name not in self._gravity_blocks:
                    continue
                if self._can_fall_through(instance.get_block(cx, cy - 1, cz)):
                    key = (instance, cand)
                    if key not in self.check_queue.pending:
                        self.check_queue.set(key, now + 0.05)

    async def _send_to(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    async def _start_fall(self, key: tuple[object, tuple[int, int, int]]) -> None:
        if not self._active or self._context is None:
            return
        instance, pos = key
        if self._context.server.instances.get(instance.name) is not instance:
            return
        x, y, z = pos
        e = instance.encoder
        if not (abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y < y < e.min_y + e.height):
            return
        state = instance.get_block(x, y, z)
        if state == 0:
            return
        block_name = self.interactions.block(state).name
        if block_name not in self._gravity_blocks:
            return
        if not self._can_fall_through(instance.get_block(x, y - 1, z)):
            return
        if len(self._falling) >= self.max_falling:
            return

        instance.set_block(x, y, z, 0)
        events = self._context.server.events
        if events.has(BlocksChangedEvent):
            await events.emit(BlocksChangedEvent(instance, ((pos, state, 0),)))
        await broadcast_changes(instance, {pos: 0}, previous={pos: state})

        eid = self._context.server.next_entity_id()
        fb = _FallingBlock(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            instance=instance,
            state=state,
            block_name=block_name,
            bx=x,
            bz=z,
            x=x + 0.5,
            y=float(y),
            z=z + 0.5,
            start_y=float(y),
        )
        self._falling[eid] = fb

        chunk_x, chunk_z = x // 16, z // 16
        spawn_pkt = SpawnEntity(
            fb.entity_id,
            fb.uuid,
            FALLING_BLOCK_ENTITY_TYPE,
            fb.x,
            fb.y,
            fb.z,
            0,
            0,
            velocity=(0.0, 0.0, 0.0),
            object_data=fb.state,
        )
        for player in tuple(instance.players):
            if player.instance is instance and player.connection.play_joined and not player.connection.closing and player.has_chunk(chunk_x, chunk_z):
                if await self._send_to(player, spawn_pkt):
                    fb.viewers.add(player)

        self._ensure_worker()

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._falling and self._worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="falling-blocks")
        self._worker.add_done_callback(self._finished)

    def _finished(self, task) -> None:
        if self._worker is task:
            self._worker = None

    async def _run(self) -> None:
        try:
            while self._active and self._falling:
                start = self.clock()
                await self.step()
                if self._active and self._falling:
                    await asyncio.sleep(max(0.0, 0.05 - (self.clock() - start)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    async def _drop_block(self, instance, pos: tuple[int, int, int], block_name: str) -> None:
        if self.items is None or not self.items._active:
            return
        if not world_game_rule(instance, "block_drops", True):
            return
        try:
            item_id = self.gdata.item_id(block_name)
        except ValueError:
            return
        center = (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)
        try:
            with self.items.reserve(instance, ((ItemStack(item_id, 1), center, (0.0, 0.12, 0.0)),)) as batch:
                batch.commit()
                await batch.publish()
        except (MemoryError, RuntimeError, ValueError):
            pass

    async def _anvil_impact_damage(self, fb: _FallingBlock, pos: tuple[int, int, int]) -> None:
        fall_dist = fb.start_y - pos[1]
        if fall_dist <= 1.0:
            return
        dmg = min(40.0, max(1.0, (fall_dist - 1.0) * 2.0))
        x0, y0, z0 = pos
        inst = fb.instance
        if self.vitals is not None and self.vitals._active:
            for player in tuple(inst.players):
                px, py, pz = player.position
                if x0 <= px < x0 + 1 and y0 - 0.5 <= py <= y0 + 1.2 and z0 <= pz < z0 + 1:
                    if player.game_mode in (0, 2) and self.vitals.can_act(player):
                        await self.vitals.damage(player, dmg, damage_type="minecraft:falling_anvil")
        if self.entities is not None and self.entities._active:
            for entity in tuple(self.entities.entities):
                if entity.instance is not inst or entity.dead:
                    continue
                ex, ey, ez = entity.position
                if x0 <= ex < x0 + 1 and y0 - 0.5 <= ey <= y0 + 1.2 and z0 <= ez < z0 + 1:
                    await self.entities.damage(entity, dmg, damage_type="minecraft:falling_anvil")

    async def _finish_landing(self, fb: _FallingBlock, target_pos: tuple[int, int, int], place_state: int | None) -> None:
        self._falling.pop(fb.entity_id, None)
        rm = RemoveEntities((fb.entity_id,))
        for player in tuple(fb.viewers):
            await self._send_to(player, rm)
        fb.viewers.clear()

        if place_state is None:
            return
        inst = fb.instance
        if self._context is None or self._context.server.instances.get(inst.name) is not inst:
            return
        x, y, z = target_pos
        existing = inst.get_block(x, y, z)
        if self._is_replaceable_landing(existing):
            inst.set_block(x, y, z, place_state)
            events = self._context.server.events
            if events.has(BlocksChangedEvent):
                await events.emit(BlocksChangedEvent(inst, ((target_pos, existing, place_state),)))
            await broadcast_changes(inst, {target_pos: place_state}, previous={target_pos: existing})
            if fb.block_name in _ANVIL_BLOCKS:
                await self._anvil_impact_damage(fb, target_pos)
        else:
            await self._drop_block(inst, target_pos, fb.block_name)

    async def step(self) -> int:
        if not self._active or not self._falling:
            return 0
        count = 0
        for eid, fb in tuple(self._falling.items()):
            inst = fb.instance
            if self._context is None or self._context.server.instances.get(inst.name) is not inst:
                self._falling.pop(eid, None)
                continue
            count += 1
            old_y = fb.y
            fb.vy = max(-3.92, (fb.vy - 0.04) * 0.98)
            fb.y += fb.vy
            e = inst.encoder
            top_y = min(e.min_y + e.height - 1, math.floor(old_y))
            bot_y = math.floor(fb.y)
            if bot_y < e.min_y and top_y < bot_y:
                await self._finish_landing(fb, (fb.bx, bot_y, fb.bz), None)
                continue
            landed = False
            for cur_y in range(top_y, bot_y - 1, -1):
                if cur_y < e.min_y:
                    await self._finish_landing(fb, (fb.bx, cur_y, fb.bz), None)
                    landed = True
                    break
                at_state = inst.get_block(fb.bx, cur_y, fb.bz)
                if fb.block_name in self._concrete_map and self.interactions.block(at_state).name == "water":
                    await self._finish_landing(fb, (fb.bx, cur_y, fb.bz), self._concrete_map[fb.block_name])
                    landed = True
                    break
                if not self._can_fall_through(at_state):
                    boxes = tuple(self.interactions.boxes(at_state))
                    max_top = max((b[4] for b in boxes), default=1.0)
                    land_y = cur_y if max_top < 0.875 else min(e.min_y + e.height - 1, cur_y + 1)
                    await self._finish_landing(fb, (fb.bx, land_y, fb.bz), fb.state)
                    landed = True
                    break
            if landed:
                continue

            pos_pkt = EntityPositionSync(fb.entity_id, fb.x, fb.y, fb.z, 0.0, 0.0, False, 0.0, fb.vy, 0.0)
            vel_pkt = EntityVelocity(fb.entity_id, (0.0, fb.vy, 0.0))
            for player in tuple(fb.viewers):
                if player.instance is not inst or player.connection.closing:
                    fb.viewers.discard(player)
                    continue
                await self._send_to(player, pos_pkt)
                await self._send_to(player, vel_pkt)
        return count

    async def close(self) -> None:
        self._active = False
        await self.check_queue.close()
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        for fb in tuple(self._falling.values()):
            rm = RemoveEntities((fb.entity_id,))
            for player in tuple(fb.viewers):
                await self._send_to(player, rm)
            fb.viewers.clear()
        self._falling.clear()
