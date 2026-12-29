"""Bosses (Ender Dragon & Wither), End Crystals, Exit Portal, Dragon Egg, End Gateway, Golems & Fireballs."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time
import uuid as uuid_lib

from ..events import (
    BlocksChangedEvent,
    EntityDeathEvent,
    InventoryPacketEvent,
    PacketReceiveEvent,
    PlayerJoinEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldChangedEvent,
    PlayerWorldResetEvent,
)
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import EntityVelocity, RemoveEntities, SpawnEntity
from ..protocol.packets.gameplay import BlockAck, ItemStack, PlayerDigging, UseItemOn
from ..protocol.packets.hud import BossBar
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from ..statistics import award_stat
from ..world.block_ray import BlockRay
from ..world.end import EndGenerator
from .block_interaction import broadcast_block_sound, broadcast_changes, publish_changes
from .block_rules import FACES, offset
from .entities import LivingEntity
from .projectile_view import publish_motion, sync_projectile

END_CRYSTAL_TYPE = 45
DRAGON_FIREBALL_TYPE = 37
WITHER_SKULL_TYPE = 147
FIREBALL_TYPE = 52
SMALL_FIREBALL_TYPE = 118
_FIREBALL_TYPES = {
    "dragon_fireball": DRAGON_FIREBALL_TYPE,
    "wither_skull": WITHER_SKULL_TYPE,
    "fireball": FIREBALL_TYPE,
    "small_fireball": SMALL_FIREBALL_TYPE,
}


@dataclass(slots=True)
class _EndCrystal:
    entity_id: int
    uuid: uuid_lib.UUID
    instance: object
    x: float
    y: float
    z: float
    placed_by_player: bool = False
    viewers: set = field(default_factory=set)


@dataclass(slots=True)
class _Fireball:
    entity_id: int
    uuid: uuid_lib.UUID
    kind: str  # "dragon_fireball", "wither_skull", "fireball", "small_fireball"
    entity_type: int
    instance: object
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    shooter: object
    shooter_id: int
    age: int = 0
    viewers: set = field(default_factory=set)

    @property
    def owner_id(self):
        return self.shooter_id


@dataclass(slots=True)
class _DragonState:
    entity: object
    instance: object
    boss_bar_uuid: uuid_lib.UUID
    phase: str = "orbit"  # "orbit", "strafe", "charge", "perch"
    angle: float = 0.0
    phase_ticks: int = 0
    fireball_cd: int = 40
    heal_cd: int = 10
    bar_health: float = 1.
    viewers: set = field(default_factory=set)


@dataclass(slots=True)
class _WitherState:
    entity: object
    instance: object
    boss_bar_uuid: uuid_lib.UUID
    charge_ticks: int = 80
    fire_cd: int = 20
    heal_cd: int = 20
    armored: bool = False
    bar_health: float = 0.
    viewers: set = field(default_factory=set)


class BossesModule:
    """Lazy 20 Hz boss fights, End crystals, Exit portal, Dragon Egg, End gateway, golem builds & fireballs."""

    def __init__(
        self,
        inventory,
        entities,
        vitals,
        *,
        items=None,
        experience=None,
        effects=None,
        explosions=None,
        fire=None,
        activators=None,
        max_projectiles: int = 128,
        max_crystals: int = 256,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.entities = entities
        self.vitals = vitals
        self.items = items
        self.experience = experience
        self.effects = effects
        self.explosions = explosions
        self.fire = fire
        self.activators = activators
        if type(max_crystals) is not int or not 0 <= max_crystals <= 4096:
            raise ValueError("max_crystals must be 0..4096")
        self.max_crystals = max_crystals
        if type(max_projectiles) is not int or not 0 <= max_projectiles <= 4096:
            raise ValueError("max_projectiles must be 0..4096")
        self.max_projectiles = max_projectiles
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None
        self._crystals: dict[int, _EndCrystal] = {}
        self._crystal_cells = {}
        self._fireballs: dict[int, _Fireball] = {}
        self._dragons: dict[object, _DragonState] = {}
        self._withers: dict[object, _WitherState] = {}
        self._end_initialized: set[object] = set()
        self._dragon_killed_once: set[object] = set()
        self._pending_exits: dict[object, bool] = {}
        self._exit_portals: dict[object, tuple[int, int, int]] = {}
        self._worker = None
        self._unwatch_positions = None
        self._publications = set()

        self._end_crystal_item = -1
        self._nether_star_item = -1

    def setup(self, context) -> None:
        server = context.server
        if self._active or hasattr(server, "_bosses"):
            raise ValueError("only one BossesModule may be installed")
        for provider in (self.inventory, self.entities, self.vitals):
            ctx = getattr(provider, "_context", None)
            if ctx is None or ctx._closed or ctx.server is not server:
                raise ValueError("install matching inventory, entities, and vitals first")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        gdata = self.inventory.data
        try:
            self._end_crystal_item = gdata.item_id("end_crystal")
        except ValueError:
            self._end_crystal_item = -1
        try:
            self._nether_star_item = gdata.item_id("nether_star")
        except ValueError:
            self._nether_star_item = -1

        server._bosses = self
        context.provide("bosses", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        for p in (self.inventory._context, self.entities._context, self.vitals._context):
            context.add_cleanup(p.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.add_cleanup(self.entities.observe_removals(self._on_removed))

        context.on(PlayerJoinEvent, self._on_player_enter, priority=20)
        context.on(PlayerWorldChangedEvent, self._on_player_enter, priority=20)
        context.on(PlayerViewEvent, self._on_view, priority=20)
        context.on(PlayerLeaveEvent, self._on_player_leave, priority=-10)
        context.on(PlayerWorldResetEvent, self._on_player_leave, priority=-10)
        context.on(BlocksChangedEvent, self._on_blocks, priority=15)
        context.on(EntityDeathEvent, self._on_entity_death, priority=15)
        context.on(PacketReceiveEvent, self._on_raw_packet, priority=-54)
        context.on(InventoryPacketEvent, self._on_inventory_packet, priority=-35)

    def _clear(self) -> None:
        self._active = False
        if self.server is not None and getattr(self.server, "_bosses", None) is self:
            delattr(self.server, "_bosses")
        self._crystals.clear()
        self._crystal_cells.clear()
        self._fireballs.clear()
        self._dragons.clear()
        self._withers.clear()
        self._watch_positions()
        self._end_initialized.clear()
        self._dragon_killed_once.clear()
        self._pending_exits.clear()
        self._exit_portals.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, inst) -> None:
        for eid, c in tuple(self._crystals.items()):
            if c.instance is inst:
                self._discard_crystal(c)
        for eid, fb in tuple(self._fireballs.items()):
            if fb.instance is inst:
                self._fireballs.pop(eid, None)
        for ent, st in tuple(self._dragons.items()):
            if st.instance is inst:
                self._dragons.pop(ent, None)
        for ent, st in tuple(self._withers.items()):
            if st.instance is inst:
                self._withers.pop(ent, None)
        self._end_initialized.discard(inst)
        self._dragon_killed_once.discard(inst)
        self._pending_exits.pop(inst, None)
        self._exit_portals.pop(inst, None)
        self._watch_positions()

    async def _send_to(self, player, pkt) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            async with asyncio.timeout(self.write_timeout):
                await player.connection.send(pkt)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    def _watch_positions(self):
        if self._dragons or self._withers:
            if self._unwatch_positions is None:
                self._unwatch_positions = self.server.events.on(PlayerPositionEvent, self._on_position)
        elif self._unwatch_positions is not None:
            self._unwatch_positions()
            self._unwatch_positions = None

    def _has_work(self):
        return (self._fireballs or any(st.viewers for st in self._dragons.values())
                or any(st.viewers for st in self._withers.values()))

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._worker is None and self._has_work()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="voidmc-bosses")
        self._worker.add_done_callback(lambda t: setattr(self, "_worker", None) if self._worker is t else None)

    async def _run(self) -> None:
        try:
            while self._active and self._has_work():
                start = self.clock()
                await self.step()
                if self._active and self._has_work():
                    await asyncio.sleep(max(0.0, 0.05 - (self.clock() - start)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    # ------------------------------------------------------------------ Public Predicates for ArrowsModule
    def arrow_immune(self, entity) -> bool:
        """True if Ender Dragon is perched or Wither is below half HP (Wither Armor)."""
        d = self._dragons.get(entity)
        if d is not None:
            return d.phase == "perch"
        w = self._withers.get(entity)
        if w is not None:
            return w.charge_ticks > 0 or w.armored or entity.health <= entity.max_health * 0.5
        return False

    def crystal_on_path(self, world, start, end):
        """Clip the shot to the first crystal before the nearest block or actor."""
        if not self._active or not self._crystals:
            return None
        from ..world.arrow_physics import entry
        x, y, z = start
        left, right = min(x, end[0]) - 1.35, max(x, end[0]) + 1.35
        front, back = min(z, end[2]) - 1.35, max(z, end[2]) + 1.35
        nearest = None
        for crystal in self._crystals.values():
            if (crystal.instance is not world or not left <= crystal.x <= right
                    or not front <= crystal.z <= back):
                continue
            cx, cy, cz = crystal.x, crystal.y + 1., crystal.z
            if abs(cx-x) <= 1.35 and abs(cy-y) <= 1.5 and abs(cz-z) <= 1.35:
                return crystal
            point = entry(start, end, (cx-1.35, cy-1.5, cz-1.35, cx+1.35, cy+1.5, cz+1.35))
            if point is not None:
                nearest, end = crystal, point
        return nearest

    async def hit_crystal_by_arrow(self, arrow) -> bool:
        crystal = self.crystal_on_path(arrow.instance, arrow.position, arrow.position)
        if crystal is None:
            return False
        await self.destroy_crystal(crystal, attacker=arrow._owner.owner(arrow))
        return True

    # ------------------------------------------------------------------ End Initialization & Crystals
    def _ensure_end_fight(self, world) -> None:
        if not self._active or not self.entities._active or world in self._end_initialized or world.encoder.dimension != "minecraft:the_end":
            return
        gen = getattr(world, "generator", None)
        if not isinstance(gen, EndGenerator):
            return
        if len(self.entities._entities) >= self.entities.max_entities:
            return
        missing, bases = self._spire_plan(world, gen)
        if len(self._crystals) + len(missing) > self.max_crystals:
            return
        if bases and not self._commit_blocks(world, bases):
            return
        self._end_initialized.add(world)
        for pos in missing:
            self.spawn_crystal(world, pos)
        self.spawn_ender_dragon(world)

    def _spire_plan(self, world, gen):
        bedrock = self._interactions.by_name["bedrock"].default
        missing, bases = [], {}
        for sx, sz, _, top in gen._spires:
            if (world, sx, top+2, sz) in self._crystal_cells:
                continue
            if world.get_block(sx, top+1, sz) != bedrock:
                bases[sx, top+1, sz] = bedrock
            missing.append((sx+.5, float(top+2), sz+.5))
        return missing, bases

    @staticmethod
    def _commit_blocks(world, changes, *, prepared=None):
        # The fountain, its base and the seven spire caps fit into one bounded edit.
        try:
            return world._set_blocks(((*p, state, False) for p, state in changes.items()),
                                     None, 96, 96, prepared=prepared)
        except MemoryError:
            return False

    def _discard_crystal(self, crystal):
        self._crystals.pop(crystal.entity_id, None)
        self._crystal_cells.pop((crystal.instance, math.floor(crystal.x),
                                 math.floor(crystal.y), math.floor(crystal.z)), None)

    def spawn_crystal(self, world, pos: tuple[float, float, float], *, placed_by_player: bool = False) -> _EndCrystal | None:
        if (not self._active or self.server.instances.get(world.name) is not world
                or len(self._crystals) >= self.max_crystals):
            return None
        x, y, z = pos
        if not (abs(x) < 30_000_000 and abs(z) < 30_000_000 and
                world.encoder.min_y <= y < world.encoder.min_y+world.encoder.height):
            return None
        cell = world, math.floor(x), math.floor(y), math.floor(z)
        if cell in self._crystal_cells:
            return None
        eid = self.server.next_entity_id()
        crystal = _EndCrystal(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            instance=world,
            x=float(pos[0]),
            y=float(pos[1]),
            z=float(pos[2]),
            placed_by_player=placed_by_player,
        )
        self._crystals[eid] = crystal
        self._crystal_cells[cell] = crystal
        if world.players:
            self._publish_later(self._show_crystal(crystal))
        return crystal

    async def _show_crystal(self, crystal):
        for viewer in tuple(crystal.instance.players):
            await self._sync_crystal(crystal, viewer)

    async def _sync_crystal(self, crystal, player):
        if self._crystals.get(crystal.entity_id) is not crystal:
            return
        visible = (player.instance is crystal.instance and player.connection.play_joined
                   and not player.connection.closing
                   and player.has_chunk(math.floor(crystal.x)//16, math.floor(crystal.z)//16))
        if visible and player not in crystal.viewers:
            packet = SpawnEntity(crystal.entity_id, crystal.uuid, END_CRYSTAL_TYPE,
                                 crystal.x, crystal.y, crystal.z, 0, 0, object_data=1)
            crystal.viewers.add(player)
            if not await self._send_to(player, packet):
                crystal.viewers.discard(player)
        elif not visible and player in crystal.viewers:
            crystal.viewers.discard(player)
            await self._send_to(player, RemoveEntities((crystal.entity_id,)))

    async def destroy_crystal(self, crystal: _EndCrystal, *, attacker=None) -> None:
        if self._crystals.get(crystal.entity_id) is not crystal:
            return
        self._discard_crystal(crystal)
        rm = RemoveEntities((crystal.entity_id,))
        for v in tuple(crystal.viewers):
            await self._send_to(v, rm)
        crystal.viewers.clear()
        world = crystal.instance
        if self.explosions is not None and self.explosions._active:
            try:
                await self.explosions.explode(world, (crystal.x, crystal.y + 0.5, crystal.z), radius=6.0)
            except (ValueError, MemoryError):
                pass
        # Disrupt nearby dragon healing/flight with bonus crystal shatter damage
        for d_ent, dst in tuple(self._dragons.items()):
            if dst.instance is world and not d_ent.dead:
                if math.dist(d_ent.position, (crystal.x, crystal.y, crystal.z)) <= 36.0:
                    await self.entities.damage(d_ent, 10.0, damage_type="minecraft:explosion", attacker=attacker)

    def spawn_ender_dragon(self, world, pos: tuple[float, float, float] = (0.5, 92.0, 0.5)):
        if not self._active or not self.entities._active:
            return None
        for ent, dst in tuple(self._dragons.items()):
            if dst.instance is world and not ent.dead:
                return ent
        if len(self.entities._entities) >= self.entities.max_entities:
            return None
        dragon = self.entities.create(world, "ender_dragon", pos, max_health=200.0)
        if self.activators is not None:
            self.activators.activate(dragon)
        state = _DragonState(entity=dragon, instance=world, boss_bar_uuid=uuid_lib.uuid4())
        self._dragons[dragon] = state
        self._watch_positions()
        if world.players:
            self._publish_later(self._announce(state))
        return dragon

    def spawn_wither(self, world, pos: tuple[float, float, float]):
        if not self._active or not self.entities._active or len(self.entities._entities) >= self.entities.max_entities:
            return None
        wither = self.entities.create(world, "wither", pos, max_health=300.0)
        if self.activators is not None:
            self.activators.activate(wither)
        state = _WitherState(entity=wither, instance=world, boss_bar_uuid=uuid_lib.uuid4())
        self._withers[wither] = state
        self._watch_positions()
        if world.players:
            self._publish_later(self._announce(state))
        return wither

    # ------------------------------------------------------------------ Fireballs & Projectiles
    async def spawn_fireball(
        self,
        world,
        kind: str,
        origin: tuple[float, float, float],
        velocity: tuple[float, float, float],
        *,
        shooter=None,
    ) -> _Fireball | None:
        if not self._active or len(self._fireballs) >= self.max_projectiles:
            return None
        if self.server is None or self.server.instances.get(world.name) is not world:
            return None
        origin, velocity = tuple(map(float, origin)), tuple(map(float, velocity))
        if (len(origin) != 3 or not all(math.isfinite(n) and abs(n) < 30_000_000 for n in origin)
                or len(velocity) != 3 or not all(math.isfinite(v) for v in velocity)
                or math.hypot(*velocity) > 32.):
            raise ValueError("finite position and velocity up to 32 blocks per step required")
        if not world.encoder.min_y <= origin[1] < world.encoder.min_y + world.encoder.height:
            return None
        etype = _FIREBALL_TYPES.get(kind)
        if etype is None:
            raise ValueError(f"unknown fireball kind: {kind!r}")
        eid = self.server.next_entity_id()
        sid = getattr(shooter, "entity_id", 0)
        fb = _Fireball(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            kind=kind,
            entity_type=etype,
            instance=world,
            x=origin[0],
            y=origin[1],
            z=origin[2],
            vx=velocity[0],
            vy=velocity[1],
            vz=velocity[2],
            shooter=shooter,
            shooter_id=sid,
        )
        self._fireballs[eid] = fb
        self._ensure_worker()
        for viewer in tuple(world.players):
            await sync_projectile(self, self._fireballs, fb, viewer)
        return fb

    async def _remove_fireball(self, fb):
        self._fireballs.pop(fb.entity_id, None)
        if fb.viewers:
            remove = RemoveEntities((fb.entity_id,))
            for player in tuple(fb.viewers):
                if player.instance is fb.instance:
                    await self._send_to(player, remove)
            fb.viewers.clear()

    # ------------------------------------------------------------------ Exit Portal, Dragon Egg & End Gateway
    def _exit_portal_anchor(self, world) -> tuple[int, int, int]:
        if world in self._exit_portals:
            return self._exit_portals[world]
        gen = getattr(world, "generator", None)
        fy = 60
        if isinstance(gen, EndGenerator):
            _, top, _ = gen._column(0, 0)
            if top >= 20:
                fy = top
        self._exit_portals[world] = (0, fy, 0)
        return (0, fy, 0)

    def _exit_plan(self, world, *, active_portal, with_egg):
        fx, fy, fz = self._exit_portal_anchor(world)
        blocks = self._interactions.by_name
        bedrock = blocks["bedrock"].default
        portal = blocks["end_portal"].default if active_portal else 0
        changes = {}
        for dx in range(-3, 4):
            for dz in range(-3, 4):
                d2 = dx * dx + dz * dz
                if d2 <= 10:
                    changes[fx + dx, fy, fz + dz] = portal if d2 <= 2 else bedrock
                    changes[fx + dx, fy - 1, fz + dz] = bedrock
        for dy in range(1, 4):
            changes[fx, fy + dy, fz] = bedrock
        for ox, oz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            changes[fx + ox, fy + 2, fz + oz] = blocks["torch"].default
        if with_egg:
            changes[fx, fy + 4, fz] = blocks["dragon_egg"].default
        return changes

    async def _build_exit_portal(self, world, *, active_portal: bool, with_egg: bool) -> bool:
        changes = self._exit_plan(world, active_portal=active_portal, with_egg=with_egg)
        prepared = await world._prepare_edit_chunks(changes)
        if not self._active or self.server.instances.get(world.name) is not world:
            return False
        if not self._commit_blocks(world, changes, prepared=prepared):
            if any(world.get_block(*p) != state for p, state in changes.items()):
                return False
        await broadcast_changes(world, changes)
        portals = getattr(world.server, "_end_portals", None)
        if self._active and active_portal and portals is not None and portals.end is world:
            await portals.register_exit(self._exit_portal_anchor(world))
        return True

    async def _check_dragon_respawn(self, world) -> bool:
        if (not self._active or not self.entities._active
                or world.encoder.dimension != "minecraft:the_end"
                or world not in self._dragon_killed_once
                or self.server.instances.get(world.name) is not world
                or len(self.entities._entities) >= self.entities.max_entities
                or any(st.instance is world for st in self._dragons.values())):
            return False
        fx, fy, fz = self._exit_portal_anchor(world)
        blocks = self._interactions.by_name
        found = []
        for dx, dz in ((3, 0), (-3, 0), (0, 3), (0, -3)):
            crystal = self._crystal_cells.get((world, fx + dx, fy + 1, fz + dz))
            if (crystal is None or not crystal.placed_by_player
                    or world.get_block(fx + dx, fy, fz + dz) != blocks["bedrock"].default):
                return False
            found.append(crystal)
        portal = blocks["end_portal"].default
        if any(world.get_block(fx + dx, fy, fz + dz) != portal
               for dx in (-1, 0, 1) for dz in (-1, 0, 1)):
            return False
        gen = world.generator
        missing, bases = self._spire_plan(world, gen) if isinstance(gen, EndGenerator) else ([], {})
        if len(self._crystals) - len(found) + len(missing) > self.max_crystals:
            return False
        changes = self._exit_plan(world, active_portal=False, with_egg=False)
        changes.update(bases)
        if not self._commit_blocks(world, changes):
            return False

        # Commit all encounter state before yielding to a second placement or a slow viewer.
        removals = {}
        for crystal in found:
            self._discard_crystal(crystal)
            for viewer in crystal.viewers:
                removals.setdefault(viewer, []).append(crystal.entity_id)
            crystal.viewers.clear()
        for pos in missing:
            self.spawn_crystal(world, pos)
        self.spawn_ender_dragon(world)
        for viewer, ids in removals.items():
            await self._send_to(viewer, RemoveEntities(tuple(ids)))
        await broadcast_changes(world, changes)
        return True

    async def _teleport_dragon_egg(self, world, pos: tuple[int, int, int]) -> None:
        egg_id = self._interactions.by_name["dragon_egg"].default
        if world.get_block(*pos) != egg_id:
            return
        e = world.encoder
        for _ in range(32):
            nx = pos[0] + self.rng.randint(-15, 15)
            ny = pos[1] + self.rng.randint(-7, 7)
            nz = pos[2] + self.rng.randint(-15, 15)
            if not (abs(nx) < 29_999_999 and abs(nz) < 29_999_999 and e.min_y + 1 <= ny < e.min_y + e.height - 1):
                continue
            if (nx, ny, nz) != pos and world.get_block(nx, ny, nz) == 0:
                if world.set_blocks(((*pos, 0, False), (nx, ny, nz, egg_id, False))):
                    await broadcast_changes(world, {pos: 0, (nx, ny, nz): egg_id}, previous={pos: egg_id, (nx, ny, nz): 0})
                    await broadcast_block_sound(world, (nx, ny, nz), ("minecraft:entity.enderman.teleport", 8, 1.0, 1.0, 24.0))
                return

    # ------------------------------------------------------------------ Entity & Player Events
    def _publish_later(self, coroutine):
        task = asyncio.create_task(coroutine, name="voidmc-boss-publication")
        self._publications.add(task)
        task.add_done_callback(self._published)

    def _published(self, task):
        self._publications.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            from ..log import get_logger
            get_logger("bosses").error("Boss publication failed", exc_info=error)

    def _on_removed(self, entity):
        state = self._dragons.pop(entity, None) or self._withers.pop(entity, None)
        if state is None:
            return
        self._watch_positions()
        if self._active and state.viewers:
            self._publish_later(self._remove_bar(state))

    async def _remove_bar(self, state):
        if state.viewers:
            remove = BossBar(state.boss_bar_uuid, BossBar.ACTION_REMOVE)
            for viewer in tuple(state.viewers):
                await self._send_to(viewer, remove)
            state.viewers.clear()

    def _near_boss(self, state, player):
        if (not self._active or player.instance is not state.instance
                or player.connection.closing or not player.connection.play_joined):
            return False
        if isinstance(state, _DragonState):
            # The arena stays fixed while the dragon circles its center.
            return math.dist(player.position, self._exit_portal_anchor(state.instance)) <= 128.
        return math.dist(player.position, state.entity.position) <= 64.

    @staticmethod
    def _health(state):
        if isinstance(state, _WitherState) and state.charge_ticks:
            return 1. - state.charge_ticks / 80.
        return max(0., min(1., state.entity.health / state.entity.max_health))

    async def _sync_bar(self, state, player):
        watching = player in state.viewers
        if not self._near_boss(state, player) or not state.entity.alive or state.entity.dead:
            if watching:
                state.viewers.discard(player)
                await self._send_to(player, BossBar(state.boss_bar_uuid, BossBar.ACTION_REMOVE))
        elif not watching:
            dragon = isinstance(state, _DragonState)
            packet = BossBar(state.boss_bar_uuid, BossBar.ACTION_ADD,
                             "Ender Dragon" if dragon else "Wither", self._health(state),
                             BossBar.COLOR_PINK if dragon else BossBar.COLOR_PURPLE, BossBar.DIV_NONE,
                             BossBar.FLAG_DRAGON_BAR if dragon else BossBar.FLAG_DARKEN_SKY)
            state.viewers.add(player)
            if not await self._send_to(player, packet):
                state.viewers.discard(player)
            self._ensure_worker()

    async def _sync_health(self, state):
        health = self._health(state)
        if health == state.bar_health:
            return
        state.bar_health = health
        if state.viewers:
            packet = BossBar(state.boss_bar_uuid, BossBar.ACTION_UPDATE_HEALTH, health=health)
            for viewer in tuple(state.viewers):
                if viewer in state.viewers:
                    await self._send_to(viewer, packet)

    async def _announce(self, state):
        for player in tuple(state.instance.players):
            await self._sync_bar(state, player)
        if self._active and self.entities.contains(state.entity):
            await self.entities.refresh(instance=state.instance)

    async def _on_position(self, event):
        player = event.player
        for states in (self._dragons, self._withers):
            for state in tuple(states.values()):
                if state.instance is player.instance or player in state.viewers:
                    await self._sync_bar(state, player)

    async def _on_player_enter(self, event) -> None:
        world = event.player.instance
        if world is None or not self._active:
            return
        self._ensure_end_fight(world)
        if world in self._pending_exits:
            await self._open_exit(world, self._pending_exits.pop(world))
        await self._on_position(event)

    async def _on_view(self, event: PlayerViewEvent) -> None:
        if not self._active:
            return
        player = event.player
        world = player.instance
        if world is None:
            return
        self._ensure_end_fight(world)
        await self._on_position(event)
        for crystal in tuple(self._crystals.values()):
            if crystal.instance is not world:
                continue
            await self._sync_crystal(crystal, player)
        for fb in tuple(self._fireballs.values()):
            if fb.instance is world:
                await sync_projectile(self, self._fireballs, fb, player)

    async def _on_player_leave(self, event) -> None:
        player = event.player
        for st in tuple(self._dragons.values()) + tuple(self._withers.values()):
            if player in st.viewers:
                st.viewers.discard(player)
                await self._send_to(player, BossBar(st.boss_bar_uuid, BossBar.ACTION_REMOVE))
        for crystal in self._crystals.values():
            crystal.viewers.discard(player)
        for fb in self._fireballs.values():
            fb.viewers.discard(player)
            if fb.shooter is player:
                fb.shooter = None

    def _can_strike(self, player, target, height=0.):
        if (player not in target.viewers or not self.vitals.can_act(player)
                or not player.has_chunk(math.floor(target.x)//16, math.floor(target.z)//16)
                or math.dist(player.position, (target.x, target.y, target.z)) > 6.5):
            return False
        motion = getattr(self.server, "_player_motion", None)
        state = motion._states.get(player) if motion is not None else None
        inv = self.inventory.inventories.get(player)
        pose = state.pose if state else "crouching" if inv and inv.sneaking else "standing"
        x, y, z = player.position
        y += .4 if pose == "swimming" else 1.27 if pose == "crouching" else 1.62
        direction = target.x - x, target.y + height - y, target.z - z
        hit = BlockRay.projectile_block(player.instance, (x, y, z), direction)
        return hit is None or hit[0] >= 1. - 1e-7

    async def _on_raw_packet(self, event: PacketReceiveEvent) -> None:
        if (
            not self._active
            or event.cancelled
            or event.connection.state is not State.PLAY
            or not getattr(event.connection, "play_joined", False)
        ):
            return
        pkt = event.packet
        if not isinstance(pkt, Attack):
            return
        play = getattr(event.connection, "play", None)
        player = getattr(play, "player", None)
        if player is None or player.instance is None or player.game_mode == 3 or not player.can_interact:
            return

        # 1. Left-click End Crystal
        crystal = self._crystals.get(pkt.entity_id)
        if crystal is not None and crystal.instance is player.instance:
            if self._can_strike(player, crystal, 1.):
                event.cancelled = True
                await self.destroy_crystal(crystal, attacker=player)
            return

        # 2. Left-click Ghast Fireball -> Deflect along player look vector!
        fb = self._fireballs.get(pkt.entity_id)
        if fb is not None and fb.kind == "fireball" and fb.instance is player.instance:
            if self._can_strike(player, fb):
                event.cancelled = True
                yaw, pitch = player.rotation
                yr, pr = math.radians(yaw), math.radians(pitch)
                speed = 1.25
                fb.vx = -math.sin(yr) * math.cos(pr) * speed
                fb.vy = -math.sin(pr) * speed
                fb.vz = math.cos(yr) * math.cos(pr) * speed
                fb.shooter = player
                fb.shooter_id = player.entity_id
                fb.age = 0
                vel_pkt = EntityVelocity(fb.entity_id, (fb.vx, fb.vy, fb.vz))
                for v in tuple(fb.viewers):
                    await sync_projectile(self, self._fireballs, fb, v, vel_pkt)

    async def _on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, pkt = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv or not player.can_interact or player.game_mode == 3:
            return

        if isinstance(pkt, PlayerDigging) and pkt.status == 0:
            world = player.instance
            if world is not None and self.inventory.reachable(player, pkt.location):
                if self._interactions.block(world.get_block(*pkt.location)).name == "dragon_egg":
                    event.handled = True
                    await self._teleport_dragon_egg(world, pkt.location)
                    await self._send_to(player, BlockAck(pkt.sequence))
            return

        if not isinstance(pkt, UseItemOn) or pkt.hand not in (0, 1):
            return
        world = player.instance
        if world is None or not self.inventory.in_view(player, pkt.location):
            return
        pos = pkt.location
        st = world.get_block(*pos)
        bname = self._interactions.block(st).name
        if bname == "dragon_egg" and self.inventory.reachable(player, pos):
            event.handled = True
            await self._teleport_dragon_egg(world, pos)
            await self._send_to(player, BlockAck(pkt.sequence))
            return

        slot = 36 + inv.selected if pkt.hand == 0 else 45
        held = inv.slots[slot]
        if held is None or held.item_id != self._end_crystal_item:
            return
        event.handled = True
        try:
            x, y, z = pos
            if (pkt.face != 1 or bname not in ("obsidian", "bedrock")
                    or not self.inventory.reachable(player, pos)
                    or y + 1 >= world.encoder.min_y + world.encoder.height
                    or world.get_block(x, y + 1, z) != 0
                    or self.spawn_crystal(world, (x + .5, float(y + 1), z + .5),
                                          placed_by_player=True) is None):
                await self.inventory.sync_player_slot(player, slot)
                return
            consume = player.game_mode in (0, 2)
            if consume:
                inv.slots[slot] = held.with_count(held.count - 1) if held.count > 1 else None
                inv.bump()
            award_stat(player, "used", held.item_id)
            await self._check_dragon_respawn(world)
            if consume:
                await self.inventory.refresh_inventory(player)
        finally:
            await self._send_to(player, BlockAck(pkt.sequence))

    # ------------------------------------------------------------------ Golem & Wither Construction
    def _clear_and_apply(self, world, positions: tuple[tuple[int, int, int], ...]) -> bool:
        if not self.entities._active or len(self.entities._entities) >= self.entities.max_entities:
            return False
        changes = dict.fromkeys(positions, 0)
        if not self._commit_blocks(world, changes):
            return False
        self._publish_later(broadcast_changes(world, changes))
        return True

    async def _on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        world = event.instance
        for pos, _, new in event.changes:
            bname = self._interactions.block(new).name
            if bname in ("carved_pumpkin", "jack_o_lantern"):
                self._try_build_golem(world, pos)
            elif bname in ("wither_skeleton_skull", "wither_skeleton_wall_skull"):
                self._try_build_wither(world, pos)

    def _try_build_golem(self, world, head: tuple[int, int, int]) -> bool:
        x, y, z = head
        b = self._interactions
        min_y = world.encoder.min_y
        if y - 2 < min_y:
            return False
        b1 = b.block(world.get_block(x, y - 1, z)).name
        b2 = b.block(world.get_block(x, y - 2, z)).name
        if b1 == "snow_block" and b2 == "snow_block":
            if not self._clear_and_apply(world, (head, (x, y - 1, z), (x, y - 2, z))):
                return False
            mob = self.entities.create(world, "snow_golem", (x + 0.5, float(y - 2), z + 0.5), max_health=4.0)
            if self.activators is not None:
                self.activators.activate(mob)
            self._publish_later(self.entities.refresh(instance=world))
            return True
        if b1 == "iron_block" and b2 == "iron_block":
            for arm_a, arm_b in (((x - 1, y - 1, z), (x + 1, y - 1, z)), ((x, y - 1, z - 1), (x, y - 1, z + 1))):
                if b.block(world.get_block(*arm_a)).name == "iron_block" and b.block(world.get_block(*arm_b)).name == "iron_block":
                    if not self._clear_and_apply(world, (head, (x, y - 1, z), (x, y - 2, z), arm_a, arm_b)):
                        return False
                    mob = self.entities.create(world, "iron_golem", (x + 0.5, float(y - 2), z + 0.5), max_health=100.0)
                    if self.activators is not None:
                        self.activators.activate(mob)
                    self._publish_later(self.entities.refresh(instance=world))
                    return True
        return False

    def _try_build_wither(self, world, placed: tuple[int, int, int]) -> bool:
        x, y, z = placed
        b = self._interactions
        min_y = world.encoder.min_y
        if y - 2 < min_y:
            return False
        soul = frozenset(("soul_sand", "soul_soil"))
        skulls = frozenset(("wither_skeleton_skull", "wither_skeleton_wall_skull"))
        for ax, az in ((1, 0), (0, 1)):
            for shift in (-1, 0, 1):
                cx = x - ax * shift
                cz = z - az * shift
                top_blocks = ((cx - ax, y, cz - az), (cx, y, cz), (cx + ax, y, cz + az))
                mid_blocks = ((cx - ax, y - 1, cz - az), (cx, y - 1, cz), (cx + ax, y - 1, cz + az))
                foot = (cx, y - 2, cz)
                if (
                    all(b.block(world.get_block(*p)).name in skulls for p in top_blocks)
                    and all(b.block(world.get_block(*p)).name in soul for p in mid_blocks)
                    and b.block(world.get_block(*foot)).name in soul
                ):
                    if not self._clear_and_apply(world, (*top_blocks, *mid_blocks, foot)):
                        return False
                    self.spawn_wither(world, (cx + 0.5, float(y - 2), cz + 0.5))
                    return True
        return False

    # ------------------------------------------------------------------ Death Rewards & Cleanup
    async def _award_big_xp(self, world, pos: tuple[float, float, float], total: int) -> None:
        if self.experience is None or not self.experience._active or total <= 0:
            return
        xp = self.experience
        available = xp.max_items - len(xp._items) - xp.reserved_count
        count = min(available, max(1, min(10, total // 50)))
        if count <= 0:
            return
        value, extra = divmod(total, count)
        values = tuple(value + (i < extra) for i in range(count))
        try:
            with xp.reserve(world, values, pos, exact_values=True) as batch:
                batch.commit()
            await batch.publish()
        except (MemoryError, ValueError):
            pass

    async def _open_exit(self, world, first):
        if not self._active or self.server.instances.get(world.name) is not world:
            return
        opened = await self._build_exit_portal(world, active_portal=True, with_egg=first)
        if not self._active or self.server.instances.get(world.name) is not world:
            return
        if not opened:
            # Retry on the next entry, without repeating XP or polling a full block store.
            self._pending_exits[world] = first
            return
        gateways = self.server.service("end_gateways")
        if gateways is None and isinstance(world.generator, EndGenerator):
            from .end_gateways import EndGatewayModule
            gateways = EndGatewayModule(clock=self.clock)
            gateways.setup(self._context)
        if gateways is not None:
            await gateways.spawn_next(world)

    async def _on_entity_death(self, event: EntityDeathEvent) -> None:
        ent = event.entity
        if ent in self._dragons:
            dst = self._dragons.pop(ent)
            self._watch_positions()
            await self._remove_bar(dst)
            if not self._active or self.server.instances.get(dst.instance.name) is not dst.instance:
                return
            first = dst.instance not in self._dragon_killed_once
            self._dragon_killed_once.add(dst.instance)
            for v in tuple(dst.instance.players):
                if v.connection.play_joined and not v.connection.closing:
                    await self._send_to(v, NamedSound("minecraft:entity.ender_dragon.death", 6, ent.position, 4.0, 1.0))
            await self._award_big_xp(dst.instance, ent.position, 12000 if first else 500)
            if dst.instance.encoder.dimension == "minecraft:the_end":
                await self._open_exit(dst.instance, first)
            return

        if ent in self._withers:
            wst = self._withers.pop(ent)
            self._watch_positions()
            await self._remove_bar(wst)
            if self._nether_star_item >= 0 and self.items is not None and self.items._active:
                try:
                    await self.items.spawn(wst.instance, ItemStack(self._nether_star_item, 1), ent.position, (0.0, 0.2, 0.0))
                except MemoryError:
                    pass
            await self._award_big_xp(wst.instance, ent.position, 50)

    # ------------------------------------------------------------------ 20 Hz Simulation Tick
    async def step(self) -> None:
        if not self._active:
            return
        await self._step_dragons()
        await self._step_withers()
        await self._step_fireballs()

    def _target(self, state):
        nearest, distance = None, math.inf
        for player in state.viewers:
            if player.game_mode in (0, 2) and self._near_boss(state, player) and self.vitals.can_act(player):
                current = math.dist(player.position, state.entity.position)
                if current < distance:
                    nearest, distance = player, current
        return nearest

    async def _step_dragons(self) -> None:
        for ent, dst in tuple(self._dragons.items()):
            world = dst.instance
            if not self.entities.contains(ent) or ent.dead or self.server.instances.get(world.name) is not world:
                self._dragons.pop(ent, None)
                self._watch_positions()
                await self._remove_bar(dst)
                continue
            if self.auto_tick and not dst.viewers:
                continue

            if ent.health < ent.max_health:
                dst.heal_cd -= 1
                if dst.heal_cd <= 0:
                    dst.heal_cd = 10
                    x, y, z = ent.position
                    for crystal in self._crystals.values():
                        if (crystal.instance is world and
                                (crystal.x-x)**2 + (crystal.y-y)**2 + (crystal.z-z)**2 < 32**2):
                            await self.entities.heal(ent, 1.0)
                            break

            dst.phase_ticks += 1
            if dst.phase == "orbit" and dst.phase_ticks >= 120:
                dst.phase, dst.phase_ticks = "strafe", 0
            elif dst.phase == "strafe" and dst.phase_ticks >= 80:
                dst.phase, dst.phase_ticks = "charge", 0
            elif dst.phase == "charge" and dst.phase_ticks >= 60:
                dst.phase, dst.phase_ticks = "perch", 0
            elif dst.phase == "perch" and dst.phase_ticks >= 80:
                dst.phase, dst.phase_ticks = "orbit", 0

            target = self._target(dst) if dst.phase in ("charge", "strafe") else None
            ex, ey, ez = ent.position
            fx, fy, fz = self._exit_portal_anchor(world)
            if dst.phase == "perch":
                tx, ty, tz = float(fx + 0.5), float(fy + 3.0), float(fz + 0.5)
                dx, dy, dz = tx - ex, ty - ey, tz - ez
                await self.entities.move(ent, (ex + dx * 0.12, ey + dy * 0.12, ez + dz * 0.12))
            elif dst.phase == "charge" and target is not None:
                tx, ty, tz = target.position[0], target.position[1] + 1.0, target.position[2]
                dist = max(0.1, math.dist(ent.position, (tx, ty, tz)))
                nx = ex + (tx - ex) / dist * 0.65
                ny = ey + (ty - ey) / dist * 0.55
                nz = ez + (tz - ez) / dist * 0.65
                yaw = math.degrees(math.atan2(-(tx - ex), tz - ez))
                await self.entities.move(ent, (nx, ny, nz), rotation=(yaw, 0.0))
                if dist <= 3.5 and self.vitals.can_act(target):
                    await self.vitals.damage(target, 6.0, damage_type="minecraft:mob_attack", attacker=ent)
            else:
                dst.angle = (dst.angle + 0.045) % math.tau
                tx = fx + 0.5 + math.cos(dst.angle) * 28.0
                tz = fz + 0.5 + math.sin(dst.angle) * 28.0
                ty = max(float(fy + 16.0), 82.0 + math.sin(dst.angle * 2.0) * 6.0)
                yaw = math.degrees(math.atan2(-(tx - ex), tz - ez))
                await self.entities.move(ent, (ex + (tx - ex) * 0.12, ey + (ty - ey) * 0.12, ez + (tz - ez) * 0.12), rotation=(yaw, 0.0))

            dst.fireball_cd -= 1
            if dst.phase == "strafe" and target is not None and dst.fireball_cd <= 0:
                dst.fireball_cd = 35
                tx, ty, tz = target.position[0], target.position[1] + 1.0, target.position[2]
                d = max(0.1, math.dist(ent.position, (tx, ty, tz)))
                await self.spawn_fireball(
                    world,
                    "dragon_fireball",
                    (ex, ey + 1.5, ez),
                    ((tx - ex) / d * 0.9, (ty - (ey + 1.5)) / d * 0.9, (tz - ez) / d * 0.9),
                    shooter=ent,
                )

            await self._sync_health(dst)

    async def _step_withers(self) -> None:
        for ent, wst in tuple(self._withers.items()):
            world = wst.instance
            if not self.entities.contains(ent) or ent.dead or self.server.instances.get(world.name) is not world:
                self._withers.pop(ent, None)
                self._watch_positions()
                await self._remove_bar(wst)
                continue
            if self.auto_tick and not wst.viewers:
                continue

            if wst.charge_ticks > 0:
                wst.charge_ticks -= 1
                if wst.charge_ticks == 0 and self.explosions is not None and self.explosions._active:
                    try:
                        await self.explosions.explode(world, ent.position, radius=6.0)
                    except (ValueError, MemoryError):
                        pass
            else:
                wst.armored = ent.health <= ent.max_health * 0.5
                wst.heal_cd -= 1
                if wst.heal_cd <= 0:
                    wst.heal_cd = 20
                    if ent.health < ent.max_health:
                        await self.entities.heal(ent, 1.0)

                target = self._target(wst)
                if target is not None:
                    ex, ey, ez = ent.position
                    tx, ty, tz = target.position[0], target.position[1] + 5.0, target.position[2]
                    dist = max(0.1, math.dist(ent.position, (tx, ty, tz)))
                    if dist > 4.0:
                        await self.entities.move(ent, (ex + (tx - ex) / dist * 0.22, ey + (ty - ey) / dist * 0.18, ez + (tz - ez) / dist * 0.22))
                        for player in tuple(world.players):
                            await self._sync_bar(wst, player)
                    wst.fire_cd -= 1
                    if wst.fire_cd <= 0 and dist <= 48.0:
                        wst.fire_cd = 30
                        d = max(0.1, math.dist((ex, ey + 2.2, ez), (target.position[0], target.position[1] + 1.0, target.position[2])))
                        await self.spawn_fireball(
                            world,
                            "wither_skull",
                            (ex, ey + 2.2, ez),
                            (
                                (target.position[0] - ex) / d * 0.85,
                                (target.position[1] + 1.0 - (ey + 2.2)) / d * 0.85,
                                (target.position[2] - ez) / d * 0.85,
                            ),
                            shooter=ent,
                        )

            await self._sync_health(wst)

    def _fireball_target(self, fb, start, velocity, end, limit):
        closest = None
        for actor in self.entities._projectile_candidates(fb.instance, start, end, fb.shooter_id):
            half = max(.5, actor.width * .55)
            box = (-half, 0., -half, half, max(.8, actor.height), half)
            hit = BlockRay._ray_box(start, velocity, actor.position, box, limit)
            if hit is not None and (closest is None or (hit[0], actor.entity_id) < (limit, closest.entity_id)):
                limit, closest = hit[0], actor
        for player in fb.instance.players:
            if (player.instance is not fb.instance or player.entity_id == fb.shooter_id
                    or player.game_mode == 3 or not self.vitals.can_act(player)):
                continue
            hit = BlockRay._ray_box(start, velocity, player.position, (-.55, 0., -.55, .55, 1.9, .55), limit)
            if hit is not None and (closest is None or (hit[0], player.entity_id) < (limit, closest.entity_id)):
                limit, closest = hit[0], player
        return limit, closest

    async def _step_fireballs(self) -> None:
        for eid, fb in tuple(self._fireballs.items()):
            world = fb.instance
            if not self._active:
                return
            if self._fireballs.get(eid) is not fb:
                continue
            if self.server.instances.get(world.name) is not world or fb.age >= 200:
                await self._remove_fireball(fb)
                continue
            fb.age += 1
            start = fb.x, fb.y, fb.z
            velocity = fb.vx, fb.vy, fb.vz
            end = nx, ny, nz = fb.x + fb.vx, fb.y + fb.vy, fb.z + fb.vz
            block = BlockRay.projectile_block(world, start, velocity)
            distance, target = self._fireball_target(fb, start, velocity, end, block[0] if block else 1.)
            if block or target is not None:
                if block and block[0] <= distance:
                    target = None
                point = fb.x + fb.vx*distance, fb.y + fb.vy*distance, fb.z + fb.vz*distance
                await self._remove_fireball(fb)
                if self._active and self.server.instances.get(world.name) is world:
                    await self._impact_fireball(fb, point, target, block)
                continue
            e = world.encoder
            if not (e.min_y <= ny < e.min_y + e.height and abs(nx) < 30_000_000 and abs(nz) < 30_000_000):
                await self._remove_fireball(fb)
                continue

            crossed = (math.floor(fb.x)//16 != math.floor(nx)//16 or math.floor(fb.z)//16 != math.floor(nz)//16)
            fb.x, fb.y, fb.z = end
            if crossed or fb.viewers:
                await publish_motion(self, self._fireballs, fb, crossed)

    async def _light_face(self, world, block):
        fire = self.server.service("fire_physics")
        if fire is None or not fire._active:
            return
        _, base, face = block
        pos = offset(base, FACES[face])
        if not fire._inside(world, pos) or world.get_block(*pos):
            return
        state = fire.compute_fire_state(world, pos, age=0)
        if state and self._commit_blocks(world, {pos: state}):
            await publish_changes(world, {pos: state}, {pos: 0})

    async def _impact_fireball(self, fb, pos, hit_actor, block=None):
        world = fb.instance
        if hit_actor is not None and hit_actor.instance is not world:
            hit_actor = None
        shooter = fb.shooter
        if shooter is not None and not self.vitals._valid_attacker(shooter, world):
            shooter = None
        grief = not isinstance(fb.shooter, LivingEntity) or world_game_rule(world, "mob_griefing", True)
        if fb.kind == "dragon_fireball":
            for player in tuple(world.players):
                if player.instance is world and player.game_mode in (0, 2) and math.dist(player.position, pos) <= 4.:
                    await self.vitals.damage(player, 6., damage_type="minecraft:dragon_breath", attacker=shooter)
            return
        if hit_actor is not None:
            living = isinstance(hit_actor, LivingEntity)
            provider = self.entities if living else self.vitals
            if fb.kind == "wither_skull":
                applied = await provider.damage(hit_actor, 8., damage_type="minecraft:wither_skull", attacker=shooter)
                if (applied and not living and hit_actor.instance is world and self.effects is not None
                        and self.effects._active):
                    try:
                        await self.effects.apply(hit_actor, "wither", amplifier=1, duration=200)
                    except MemoryError:
                        pass
            else:
                amount = 5. if fb.kind == "small_fireball" else 6.
                if (fb.kind == "fireball" and living and hit_actor.kind.name == "ghast"
                        and shooter is not None and hasattr(shooter, "game_mode")):
                    amount = 1000.
                applied = await provider.damage(hit_actor, amount, damage_type="minecraft:fireball", attacker=shooter)
                if (applied and fb.kind == "small_fireball" and hit_actor.instance is world
                        and self.fire is not None and self.fire._active):
                    try:
                        await self.fire.ignite(hit_actor, 5.)
                    except MemoryError:
                        pass
        elif fb.kind == "small_fireball" and block and grief:
            await self._light_face(world, block)
        if fb.kind != "small_fireball" and self.explosions is not None and self.explosions._active:
            try:
                await self.explosions.explode(world, pos, radius=1.5, source=shooter, destroy_blocks=grief)
            except (ValueError, MemoryError):
                pass

    async def close(self) -> None:
        self._active = False
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        pending = tuple(task for task in self._publications if task is not asyncio.current_task())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        worlds = set()
        for st in tuple(self._dragons.values()) + tuple(self._withers.values()):
            if self.entities._retire(st.entity):
                worlds.add(st.instance)
            await self._remove_bar(st)
        for world in worlds:
            await self.entities.refresh(instance=world)
        for obj in tuple(self._crystals.values()) + tuple(self._fireballs.values()):
            rm = RemoveEntities((obj.entity_id,))
            for v in tuple(obj.viewers):
                await self._send_to(v, rm)
            obj.viewers.clear()
        self._clear()
