"""Opt-in lazy environmental hazards: void, lava, fire, magma, sweet berries, suffocation & sunlight."""
from __future__ import annotations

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
from ..protocol.packets.entities import EntityMetadata
from ..world.fire import fire_data
from ..world.weather_climate import column_height

_UNDEAD_SUNLIGHT = frozenset((
    "zombie",
    "skeleton",
    "drowned",
    "stray",
    "bogged",
    "phantom",
    "zombie_villager",
))

_NON_SUFFOCATING = frozenset((
    "glass",
    "tinted_glass",
    "ice",
    "packed_ice",
    "frosted_ice",
    "glowstone",
    "tnt",
    "slime_block",
    "honey_block",
    "barrier",
    "beacon",
    "piston",
    "sticky_piston",
    "observer",
    "redstone_block",
    "sea_lantern",
    "leaves",
))


_FREEZE_IMMUNE = frozenset(("stray", "polar_bear", "snow_golem", "wither"))
_FREEZE_VULNERABLE = frozenset(("blaze", "magma_cube", "strider"))
_LEATHER_ARMOR = frozenset(("leather_helmet", "leather_chestplate", "leather_leggings", "leather_boots"))


def _is_transparent_solid(name: str) -> bool:
    return (
        name in _NON_SUFFOCATING
        or name.endswith("_glass")
        or name.endswith("_leaves")
        or name.endswith("shulker_box")
    )


class HazardsModule:
    """Lazy DeadlineQueue-driven environmental damage with zero idle background tasks."""

    def __init__(
        self,
        *,
        vitals=None,
        entities=None,
        fire=None,
        effects=None,
        precipitation=None,
        max_pending: int = 1024,
        auto_tick: bool = True,
        clock=time.monotonic,
    ) -> None:
        self.vitals = vitals
        self.entities = entities
        self.fire = fire
        self.effects = effects
        self.precipitation = precipitation
        self.clock = clock
        self.hazard_queue = DeadlineQueue(
            self._check_actor, capacity=max_pending, fanout=8, auto=auto_tick, clock=clock
        )
        self._context = None
        self._active = False
        self.interactions = None
        self._fire_immune: frozenset[str] = frozenset()
        self._leather_ids: frozenset[int] = frozenset()
        self._last_player_pos: dict[object, tuple[float, float, float]] = {}
        self._frozen_ticks: dict[object, int] = {}
        self._freeze_damage_step: dict[object, int] = {}

    def setup(self, context) -> None:
        server = context.server
        if self._active or server.has_service("hazards"):
            raise ValueError("only one hazards module may be installed")
        self._context = context
        self._active = True
        self.interactions = interaction_data()
        self._fire_immune = fire_data()["immune"]
        gd = game_data()
        leather = []
        for n in _LEATHER_ARMOR:
            try:
                leather.append(gd.item_id(n))
            except ValueError:
                pass
        self._leather_ids = frozenset(leather)
        context.provide("hazards", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)

        if self.entities is not None:
            self.entities._hazards_service = self
            context.add_cleanup(self.entities.observe_removals(self._on_entity_removed))
            context.add_cleanup(self.entities.observe_metadata(self._frozen_metadata))
            context.on(EntityDeathEvent, lambda e: (
                self.hazard_queue.discard(("entity", e.entity)),
                self.hazard_queue.discard(("freeze_entity", e.entity)),
                self._frozen_ticks.pop(e.entity, None),
                self._freeze_damage_step.pop(e.entity, None),
            ))

        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(PlayerPositionEvent, self._on_player_moved)
        context.on(PlayerJoinEvent, self._on_player_moved)
        context.on(PlayerLeaveEvent, self._on_player_gone)
        context.on(PlayerDeathEvent, self._clear_player_hazard)
        context.on(PlayerWorldResetEvent, self._clear_player_hazard)

    def _clear_player_hazard(self, event) -> None:
        player = event.player
        self.hazard_queue.discard(("player", player))
        self.hazard_queue.discard(("freeze_player", player))
        self._frozen_ticks.pop(player, None)
        self._freeze_damage_step.pop(player, None)

    def _clear(self) -> None:
        self._active = False
        if self.entities is not None and getattr(self.entities, "_hazards_service", None) is self:
            delattr(self.entities, "_hazards_service")
        self._last_player_pos.clear()
        self._frozen_ticks.clear()
        self._freeze_damage_step.clear()
        self._context = None

    def _frozen_metadata(self, entity):
        ticks = self._frozen_ticks.get(entity, 0)
        if ticks <= 0:
            return ()
        return ((7, 1, min(140, ticks)),)

    def _wearing_leather(self, actor) -> bool:
        if self._context is None:
            return False
        inv_mod = getattr(self._context.server, "_player_inventory", None) or getattr(self._context.server, "inventory", None)
        if inv_mod is None:
            return False
        inv = inv_mod.inventories.get(actor)
        if inv is None:
            return False
        return any(inv.slots[s] is not None and inv.slots[s].item_id in self._leather_ids for s in (5, 6, 7, 8))

    @staticmethod
    def _read_block(inst, x: int, y: int, z: int, cache=None) -> int:
        if cache is None:
            return inst.get_block(x, y, z)
        key = (inst, x, y, z)
        st = cache.get(key)
        if st is None:
            st = inst.get_block(x, y, z)
            if len(cache) < 8192:
                cache[key] = st
        return st

    def _in_powder_snow(self, kind: str, actor, cache=None) -> bool:
        inst = getattr(actor, "instance", None)
        if inst is None or self.interactions is None:
            return False
        if kind == "player" and actor.game_mode in (1, 3):
            return False
        e = inst.encoder
        x, y, z = actor.position
        width, height = (0.6, 1.8) if kind == "player" else (actor.width, actor.height)
        r = width / 2.0
        min_x, max_x = math.floor(x - r + 0.001), math.floor(x + r - 0.001)
        min_y = max(e.min_y, math.floor(y + 0.001))
        max_y = min(e.min_y + e.height - 1, math.floor(y + max(0.1, height) - 0.001))
        min_z, max_z = math.floor(z - r + 0.001), math.floor(z + r - 0.001)
        if abs(min_x) >= 30_000_000 or abs(max_x) >= 30_000_000 or abs(min_z) >= 30_000_000 or abs(max_z) >= 30_000_000:
            return False
        read_fn = self._read_block
        for by in range(min_y, max_y + 1):
            for bx in range(min_x, max_x + 1):
                for bz in range(min_z, max_z + 1):
                    st = read_fn(inst, bx, by, bz, cache)
                    if st != 0 and self.interactions.block(st).name == "powder_snow":
                        return True
        return False

    async def _broadcast_frozen_ticks(self, kind: str, actor, ticks: int) -> None:
        capped = min(140, max(0, ticks))
        if kind == "entity" and self.entities is not None:
            await self.entities.refresh_metadata(actor, defaults=((7, 1, 0),))
            return
        inst = getattr(actor, "instance", None)
        if inst is None:
            return
        pkt = EntityMetadata(actor.entity_id, ((7, 1, capped),))
        cx, cz = math.floor(actor.position[0]) // 16, math.floor(actor.position[2]) // 16
        for viewer in tuple(inst.players):
            if viewer.connection.play_joined and not viewer.connection.closing:
                if viewer is actor or viewer.has_chunk(cx, cz):
                    await viewer.connection.send(pkt)

    async def _step_freeze(self, kind: str, actor) -> None:
        if not self._active:
            return
        inst = getattr(actor, "instance", None)
        if inst is None:
            self._frozen_ticks.pop(actor, None)
            self._freeze_damage_step.pop(actor, None)
            return
        if kind == "player":
            if self.vitals is None or not self.vitals._active or not self.vitals.can_act(actor) or actor.game_mode in (1, 3):
                self._frozen_ticks.pop(actor, None)
                self._freeze_damage_step.pop(actor, None)
                return
            name = "player"
        else:
            if self.entities is None or not self.entities._active or not self.entities.contains(actor) or actor.dead:
                self._frozen_ticks.pop(actor, None)
                self._freeze_damage_step.pop(actor, None)
                return
            name = actor.kind.name

        old_ticks = self._frozen_ticks.get(actor, 0)
        inside = self._in_powder_snow(kind, actor) and not (kind == "player" and self._wearing_leather(actor))
        cap = 440 if (kind == "entity" and name == "skeleton") else 140
        new_ticks = min(cap, old_ticks + 2) if inside else max(0, old_ticks - 4)
        self._frozen_ticks[actor] = new_ticks

        if min(140, new_ticks) != min(140, old_ticks):
            await self._broadcast_frozen_ticks(kind, actor, new_ticks)

        if kind == "entity" and name == "skeleton" and new_ticks >= 440:
            self._frozen_ticks.pop(actor, None)
            self._freeze_damage_step.pop(actor, None)
            pos, rot = actor.position, actor.rotation
            await self.entities.remove(actor)
            await self.entities.spawn(inst, "stray", pos, rotation=rot)
            return

        if inside and new_ticks >= 140:
            step = self._freeze_damage_step.get(actor, 0) + 1
            self._freeze_damage_step[actor] = step
            if step >= 20:
                self._freeze_damage_step[actor] = 0
                if world_game_rule(inst, "freeze_damage", True):
                    dmg = 5.0 if name in _FREEZE_VULNERABLE else 0.0 if name in _FREEZE_IMMUNE else 1.0
                    if dmg > 0.0:
                        if kind == "player":
                            await self.vitals.damage(actor, dmg, damage_type="minecraft:freeze")
                        else:
                            await self.entities.damage(actor, dmg, damage_type="minecraft:freeze")
        else:
            self._freeze_damage_step.pop(actor, None)

        if new_ticks > 0:
            qkind = "freeze_player" if kind == "player" else "freeze_entity"
            self.hazard_queue.set((qkind, actor), self.clock() + 0.1)
        else:
            self._frozen_ticks.pop(actor, None)
            self._freeze_damage_step.pop(actor, None)

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.hazard_queue.pending):
            actor = key[1]
            if getattr(actor, "instance", None) is instance:
                self.hazard_queue.discard(key)
        for player in tuple(self._last_player_pos):
            if getattr(player, "instance", None) is instance:
                self._last_player_pos.pop(player, None)

    def _on_entity_removed(self, entity) -> None:
        self.hazard_queue.discard(("entity", entity))
        self.hazard_queue.discard(("freeze_entity", entity))
        self._frozen_ticks.pop(entity, None)
        self._freeze_damage_step.pop(entity, None)

    def _on_player_gone(self, event) -> None:
        self._last_player_pos.pop(event.player, None)
        self._clear_player_hazard(event)

    def _is_player_crouching(self, player) -> bool:
        if self._context is None:
            return False
        motion = getattr(self._context.server, "_player_motion", None)
        if motion is None:
            return False
        state = motion._states.get(player)
        return bool(state is not None and state.crouching)

    def _is_fire_immune(self, kind: str, actor) -> bool:
        if kind == "player":
            if self.effects is not None and self.effects._active:
                if self.effects.level(actor, "fire_resistance") > 0:
                    return True
            return False
        return actor.kind.name in self._fire_immune

    def _probe_hazard(self, kind: str, actor, *, moved: bool = False, cache=None) -> tuple[float, str, float, bool] | None:
        """Return (damage, damage_type, ignite_seconds, bypass_immunity) or None."""
        inst = getattr(actor, "instance", None)
        if inst is None:
            return None
        e = inst.encoder
        x, y, z = actor.position

        # 1. Void (applies even in Creative for players)
        if y < e.min_y - 64:
            return (4.0, "minecraft:out_of_world", 0.0, False)

        if kind == "player" and actor.game_mode in (1, 3):
            return None

        if kind == "player":
            width, height = 0.6, 1.8
            eye_y = y + (1.27 if self._is_player_crouching(actor) else 1.62)
        else:
            width, height = actor.width, actor.height
            eye_y = y + actor.kind.eye_height

        r = width / 2.0
        min_x = math.floor(x - r + 0.001)
        max_x = math.floor(x + r - 0.001)
        min_y = max(e.min_y, math.floor(y + 0.001))
        max_y = min(e.min_y + e.height - 1, math.floor(y + max(0.1, height) - 0.001))
        min_z = math.floor(z - r + 0.001)
        max_z = math.floor(z + r - 0.001)

        fire_allowed = world_game_rule(inst, "fire_damage", True)
        fire_immune = self._is_fire_immune(kind, actor)

        in_lava = False
        fire_dmg = 0.0
        in_berry = False

        if abs(min_x) < 30_000_000 and abs(max_x) < 30_000_000 and abs(min_z) < 30_000_000 and abs(max_z) < 30_000_000:
            read_fn = self._read_block
            for by in range(min_y, max_y + 1):
                for bx in range(min_x, max_x + 1):
                    for bz in range(min_z, max_z + 1):
                        st = read_fn(inst, bx, by, bz, cache)
                        if st == 0:
                            continue
                        block = self.interactions.block(st)
                        bname = block.name
                        if bname == "lava":
                            in_lava = True
                        elif bname == "soul_fire":
                            fire_dmg = max(fire_dmg, 2.0)
                        elif bname == "fire":
                            fire_dmg = max(fire_dmg, 1.0)
                        elif bname == "campfire" and block.properties(st).get("lit") is True:
                            fire_dmg = max(fire_dmg, 1.0)
                        elif bname == "soul_campfire" and block.properties(st).get("lit") is True:
                            fire_dmg = max(fire_dmg, 2.0)
                        elif bname == "sweet_berry_bush":
                            in_berry = True

        if in_lava and fire_allowed and not fire_immune:
            return (4.0, "minecraft:lava", 15.0, False)
        if fire_dmg > 0.0 and fire_allowed and not fire_immune:
            return (fire_dmg, "minecraft:in_fire", 8.0, False)

        # 4. Magma block below feet
        below_y = math.floor(y - 0.1)
        if fire_allowed and not fire_immune and e.min_y <= below_y < e.min_y + e.height:
            bx, bz = math.floor(x), math.floor(z)
            if abs(bx) < 30_000_000 and abs(bz) < 30_000_000:
                if self.interactions.block(self._read_block(inst, bx, below_y, bz, cache)).name == "magma_block":
                    if not (kind == "player" and self._is_player_crouching(actor)):
                        return (1.0, "minecraft:hot_floor", 0.0, False)

        # 5. Sweet berry bush (requires movement for players, or periodic inside for mobs)
        if in_berry and moved:
            return (1.0, "minecraft:sweet_berry_bush", 0.0, False)

        # 6. Suffocation inside opaque full-cube block at eye position
        if kind == "player":
            ex, ey, ez = math.floor(x), math.floor(eye_y), math.floor(z)
            if abs(ex) < 30_000_000 and abs(ez) < 30_000_000 and e.min_y <= ey < e.min_y + e.height:
                st = self._read_block(inst, ex, ey, ez, cache)
                if st != 0 and self.interactions.full_cube(st):
                    bname = self.interactions.block(st).name
                    if not _is_transparent_solid(bname):
                        return (1.0, "minecraft:in_wall", 0.0, False)

        return None

    async def check_sunlight(self, entity) -> bool:
        """Ignite exposed undead mobs during clear daytime in the Overworld."""
        if not self._active or self.fire is None or not self.fire._active:
            return False
        if self.entities is None or not self.entities.contains(entity) or entity.dead:
            return False
        if entity.kind.name not in _UNDEAD_SUNLIGHT or self.fire.is_burning(entity):
            return False
        inst = entity.instance
        if inst is None or (inst.encoder.dimension_type_id != 0 and "overworld" not in inst.level_name):
            return False
        if not 0 <= (inst.time_of_day % 24000) < 12542:
            return False
        ex, ey, ez = entity.position
        bx, bz = math.floor(ex), math.floor(ez)
        by = math.floor(ey)
        e = inst.encoder
        if abs(bx) >= 30_000_000 or abs(bz) >= 30_000_000 or not e.min_y <= by < e.min_y + e.height:
            return False
        cx, cz = bx // 16, bz // 16
        lit_cached = inst.lighting.cached(inst, cx, cz) if inst.lighting is not None else None
        if (cx, cz) not in inst._modified and (cx, cz) not in inst.cache._items and lit_cached is None and hasattr(inst.generator, "height_at"):
            col_h = inst.generator.height_at(bx, bz) + 1
        else:
            col_h = column_height(inst, bx, bz)
        if math.floor(ey + entity.height) < col_h:
            return False
        if self.precipitation is not None and getattr(self.precipitation, "_active", False):
            if self.precipitation.raining_at(inst, (bx, by, bz)):
                return False
        st = inst.get_block(bx, by, bz)
        if st != 0 and self.interactions.block(st).name == "water":
            return False
        return await self.fire.ignite(entity, 8.0)

    def _schedule_actor(self, kind: str, actor, delay: float = 0.0) -> None:
        key = (kind, actor)
        if key not in self.hazard_queue.pending:
            try:
                self.hazard_queue.set(key, self.clock() + delay)
            except RuntimeError:
                pass

    def on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        inst = event.instance
        if self.vitals is not None and self.vitals._active:
            for player in tuple(inst.players):
                if player.game_mode == 3 or not self.vitals.can_act(player):
                    continue
                if self._probe_hazard("player", player, moved=False) is not None:
                    self._schedule_actor("player", player, 0.0)
        if self.entities is not None and self.entities._active:
            for entity in tuple(self.entities.entities):
                if entity.instance is inst and not entity.dead:
                    self.notify_entity_moved(entity)

    async def _on_player_moved(self, event) -> None:
        if not self._active or self.vitals is None or not self.vitals._active:
            return
        player = event.player
        if player.game_mode == 3 or not self.vitals.can_act(player):
            self.hazard_queue.discard(("player", player))
            return
        pos = player.position
        prev = self._last_player_pos.get(player)
        self._last_player_pos[player] = pos
        moved = prev is not None and ((pos[0] - prev[0]) ** 2 + (pos[2] - prev[2]) ** 2) > 1e-4
        hit = self._probe_hazard("player", player, moved=moved)
        key = ("player", player)
        if hit is not None:
            if key not in self.hazard_queue.pending:
                dmg, dmg_type, ignite_s, bypass = hit
                if ignite_s > 0.0 and self.fire is not None and self.fire._active:
                    await self.fire.ignite(player, ignite_s)
                await self.vitals.damage(player, dmg, damage_type=dmg_type, bypass_immunity=bypass)
                if self._active and self.vitals.can_act(player) and self._probe_hazard("player", player, moved=True) is not None:
                    self._schedule_actor("player", player, 0.5)
        else:
            self.hazard_queue.discard(key)
        if self._in_powder_snow("player", player) and not self._wearing_leather(player):
            self._schedule_actor("freeze_player", player, 0.1)

    def notify_entity_moved(self, entity, *, cache=None) -> None:
        if not self._active or self.entities is None or not self.entities._active:
            return
        if entity.dead or not self.entities.contains(entity):
            self.hazard_queue.discard(("entity", entity))
            self.hazard_queue.discard(("freeze_entity", entity))
            return
        if self._probe_hazard("entity", entity, moved=True, cache=cache) is not None:
            self._schedule_actor("entity", entity, 0.0)
        elif (
            entity.kind.name in _UNDEAD_SUNLIGHT
            and self.fire is not None
            and self.fire._active
            and not self.fire.is_burning(entity)
        ):
            self._schedule_actor("sunlight", entity, 0.1)
        else:
            self.hazard_queue.discard(("entity", entity))
        if self._in_powder_snow("entity", entity, cache=cache):
            self._schedule_actor("freeze_entity", entity, 0.1)

    async def _check_actor(self, key: tuple[str, object]) -> None:
        if not self._active:
            return
        kind, actor = key
        if kind == "freeze_player":
            await self._step_freeze("player", actor)
            return
        if kind == "freeze_entity":
            await self._step_freeze("entity", actor)
            return
        if kind == "sunlight":
            await self.check_sunlight(actor)
            return
        if kind == "player":
            if (
                self.vitals is None
                or not self.vitals._active
                or not self.vitals.can_act(actor)
                or actor.game_mode == 3
            ):
                return
            hit = self._probe_hazard("player", actor, moved=False)
            if hit is None:
                return
            dmg, dmg_type, ignite_s, bypass = hit
            if ignite_s > 0.0 and self.fire is not None and self.fire._active:
                await self.fire.ignite(actor, ignite_s)
            await self.vitals.damage(actor, dmg, damage_type=dmg_type, bypass_immunity=bypass)
            if self._active and self.vitals.can_act(actor) and self._probe_hazard("player", actor, moved=False) is not None:
                self.hazard_queue.set(key, self.clock() + 0.5)
        elif kind == "entity":
            if (
                self.entities is None
                or not self.entities._active
                or not self.entities.contains(actor)
                or actor.dead
            ):
                return
            hit = self._probe_hazard("entity", actor, moved=True)
            if hit is None:
                return
            dmg, dmg_type, ignite_s, bypass = hit
            if ignite_s > 0.0 and self.fire is not None and self.fire._active:
                await self.fire.ignite(actor, ignite_s)
            await self.entities.damage(actor, dmg, damage_type=dmg_type, bypass_immunity=bypass)
            if self._active and self.entities.contains(actor) and not actor.dead and self._probe_hazard("entity", actor, moved=False) is not None:
                self.hazard_queue.set(key, self.clock() + 0.5)

    async def close(self) -> None:
        self._active = False
        await self.hazard_queue.close()
        self._last_player_pos.clear()
        self._frozen_ticks.clear()
        self._freeze_damage_step.clear()
