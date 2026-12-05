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
from ..interaction_data import interaction_data
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import EntityPositionSync, EntityVelocity, RemoveEntities, SpawnEntity, angle_byte
from ..protocol.packets.gameplay import BlockAck, ItemStack, PlayerDigging, UseItemOn
from ..protocol.packets.hud import BossBar
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from ..world.end import EndGenerator
from .block_interaction import broadcast_block_sound, broadcast_changes

END_CRYSTAL_TYPE = 45
DRAGON_FIREBALL_TYPE = 37
WITHER_SKULL_TYPE = 147
FIREBALL_TYPE = 52
SMALL_FIREBALL_TYPE = 118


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
        self._fireballs: dict[int, _Fireball] = {}
        self._dragons: dict[object, _DragonState] = {}
        self._withers: dict[object, _WitherState] = {}
        self._end_initialized: set[object] = set()
        self._dragon_killed_once: set[object] = set()
        self._exit_portals: dict[object, tuple[int, int, int]] = {}
        self._gateways: dict[object, tuple[int, int, int]] = {}
        self._worker = None

        self._end_crystal_item = -1
        self._nether_star_item = -1
        self._wither_effect_id = -1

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
        try:
            self._wither_effect_id = server.registries.index_of("minecraft:mob_effect", "minecraft:wither")
        except KeyError:
            self._wither_effect_id = -1

        server._bosses = self
        context.provide("bosses", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        for p in (self.inventory._context, self.entities._context, self.vitals._context):
            context.add_cleanup(p.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        context.on(PlayerJoinEvent, self._on_player_enter, priority=20)
        context.on(PlayerWorldChangedEvent, self._on_player_enter, priority=20)
        context.on(PlayerViewEvent, self._on_view, priority=20)
        context.on(PlayerPositionEvent, self._on_player_move, priority=25)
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
        self._fireballs.clear()
        self._dragons.clear()
        self._withers.clear()
        self._end_initialized.clear()
        self._dragon_killed_once.clear()
        self._exit_portals.clear()
        self._gateways.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, inst) -> None:
        for eid, c in tuple(self._crystals.items()):
            if c.instance is inst:
                self._crystals.pop(eid, None)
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
        self._exit_portals.pop(inst, None)
        self._gateways.pop(inst, None)

    async def _send_to(self, player, pkt) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(pkt), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and (self._dragons or self._withers or self._fireballs) and self._worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="voidmc-bosses")
        self._worker.add_done_callback(lambda t: setattr(self, "_worker", None) if self._worker is t else None)

    async def _run(self) -> None:
        try:
            while self._active and (self._dragons or self._withers or self._fireballs):
                start = self.clock()
                await self.step()
                if self._active and (self._dragons or self._withers or self._fireballs):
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

    async def hit_crystal_by_arrow(self, arrow) -> bool:
        if not self._active or not self._crystals:
            return False
        ax, ay, az = arrow.position
        inst = arrow.instance
        for eid, crystal in tuple(self._crystals.items()):
            if crystal.instance is not inst:
                continue
            if abs(crystal.x - ax) <= 1.35 and abs((crystal.y + 1.0) - ay) <= 1.5 and abs(crystal.z - az) <= 1.35:
                await self.destroy_crystal(crystal, attacker=arrow.owner(arrow))
                return True
        return False

    # ------------------------------------------------------------------ End Initialization & Crystals
    def _ensure_end_fight(self, world) -> None:
        if not self._active or world in self._end_initialized or world.encoder.dimension != "minecraft:the_end":
            return
        gen = getattr(world, "generator", None)
        if not isinstance(gen, EndGenerator):
            return
        self._end_initialized.add(world)
        self._spawn_spire_crystals(world, gen)
        self.spawn_ender_dragon(world)

    def _spawn_spire_crystals(self, world, gen: EndGenerator) -> None:
        bedrock = self._interactions.by_name["bedrock"].default
        for sx, sz, _, top in gen._spires:
            world.set_blocks(((sx, top + 1, sz, bedrock, False),))
            self.spawn_crystal(world, (sx + 0.5, float(top + 2), sz + 0.5), placed_by_player=False)

    def spawn_crystal(self, world, pos: tuple[float, float, float], *, placed_by_player: bool = False) -> _EndCrystal | None:
        if not self._active or self.server.instances.get(world.name) is not world:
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
        pkt = SpawnEntity(eid, crystal.uuid, END_CRYSTAL_TYPE, crystal.x, crystal.y, crystal.z, 0, 0, object_data=1)
        cx, cz = math.floor(crystal.x) // 16, math.floor(crystal.z) // 16
        for viewer in tuple(world.players):
            if viewer.instance is world and viewer.connection.play_joined and not viewer.connection.closing and viewer.has_chunk(cx, cz):
                crystal.viewers.add(viewer)
                asyncio.ensure_future(self._send_to(viewer, pkt))
        return crystal

    async def destroy_crystal(self, crystal: _EndCrystal, *, attacker=None) -> None:
        if crystal.entity_id not in self._crystals:
            return
        self._crystals.pop(crystal.entity_id, None)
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
        dragon = self.entities.create(world, "ender_dragon", pos, max_health=200.0)
        if self.activators is not None:
            self.activators.activate(dragon)
        state = _DragonState(entity=dragon, instance=world, boss_bar_uuid=uuid_lib.uuid4())
        self._dragons[dragon] = state
        for viewer in tuple(world.players):
            if viewer.instance is world and viewer.connection.play_joined and not viewer.connection.closing:
                state.viewers.add(viewer)
                asyncio.ensure_future(
                    self._send_to(
                        viewer,
                        BossBar(state.boss_bar_uuid, BossBar.ACTION_ADD, "Ender Dragon", 1.0, BossBar.COLOR_PINK, BossBar.DIV_NONE, BossBar.FLAG_DRAGON_BAR),
                    )
                )
        asyncio.ensure_future(self.entities.refresh(instance=world))
        self._ensure_worker()
        return dragon

    def spawn_wither(self, world, pos: tuple[float, float, float]):
        if not self._active or not self.entities._active:
            return None
        wither = self.entities.create(world, "wither", pos, max_health=300.0)
        if self.activators is not None:
            self.activators.activate(wither)
        state = _WitherState(entity=wither, instance=world, boss_bar_uuid=uuid_lib.uuid4())
        self._withers[wither] = state
        for viewer in tuple(world.players):
            if viewer.instance is world and viewer.connection.play_joined and not viewer.connection.closing:
                if math.dist(viewer.position, pos) <= 64.0:
                    state.viewers.add(viewer)
                    asyncio.ensure_future(
                        self._send_to(
                            viewer,
                            BossBar(state.boss_bar_uuid, BossBar.ACTION_ADD, "Wither", 0.0, BossBar.COLOR_PURPLE, BossBar.DIV_NONE, BossBar.FLAG_DARKEN_SKY),
                        )
                    )
        asyncio.ensure_future(self.entities.refresh(instance=world))
        self._ensure_worker()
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
        etype_map = {
            "dragon_fireball": DRAGON_FIREBALL_TYPE,
            "wither_skull": WITHER_SKULL_TYPE,
            "fireball": FIREBALL_TYPE,
            "small_fireball": SMALL_FIREBALL_TYPE,
        }
        etype = etype_map.get(kind)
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
            x=float(origin[0]),
            y=float(origin[1]),
            z=float(origin[2]),
            vx=float(velocity[0]),
            vy=float(velocity[1]),
            vz=float(velocity[2]),
            shooter=shooter,
            shooter_id=sid,
        )
        self._fireballs[eid] = fb
        pkt = SpawnEntity(eid, fb.uuid, etype, fb.x, fb.y, fb.z, 0, 0, velocity=(fb.vx, fb.vy, fb.vz), object_data=sid)
        cx, cz = math.floor(fb.x) // 16, math.floor(fb.z) // 16
        for viewer in tuple(world.players):
            if viewer.instance is world and viewer.connection.play_joined and not viewer.connection.closing and viewer.has_chunk(cx, cz):
                if await self._send_to(viewer, pkt):
                    fb.viewers.add(viewer)
        self._ensure_worker()
        return fb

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

    async def _build_exit_portal(self, world, *, active_portal: bool, with_egg: bool) -> None:
        fx, fy, fz = self._exit_portal_anchor(world)
        b = self._interactions.by_name
        bedrock = b["bedrock"].default
        portal = b["end_portal"].default if active_portal else 0
        egg = b["dragon_egg"].default
        torch = b["torch"].default
        changes: list[tuple[int, int, int, int, bool]] = []
        changed_map: dict[tuple[int, int, int], int] = {}
        for dx in range(-3, 4):
            for dz in range(-3, 4):
                d2 = dx * dx + dz * dz
                if d2 <= 2:
                    st = portal
                elif d2 <= 10 and abs(dx) <= 3 and abs(dz) <= 3:
                    st = bedrock if abs(dx) < 3 or abs(dz) < 3 else 0
                else:
                    continue
                pos = (fx + dx, fy, fz + dz)
                changes.append((*pos, st, False))
                changed_map[pos] = st
                changes.append((fx + dx, fy - 1, fz + dz, bedrock, False))
                changed_map[(fx + dx, fy - 1, fz + dz)] = bedrock
        for dy in range(1, 4):
            pos = (fx, fy + dy, fz)
            changes.append((*pos, bedrock, False))
            changed_map[pos] = bedrock
        for ox, oz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            tpos = (fx + ox, fy + 2, fz + oz)
            changes.append((*tpos, torch, False))
            changed_map[tpos] = torch
        if with_egg:
            epos = (fx, fy + 4, fz)
            changes.append((*epos, egg, False))
            changed_map[epos] = egg

        for i in range(0, len(changes), 64):
            world.set_blocks(tuple(changes[i : i + 64]))
        await broadcast_changes(world, changed_map)

    async def _spawn_gateway(self, world) -> None:
        if world in self._gateways:
            return
        gen = getattr(world, "generator", None)
        gx, gz = 76, 0
        gy = 75
        if isinstance(gen, EndGenerator):
            _, top, _ = gen._column(gx, gz)
            if top > 10:
                gy = top + 14
        b = self._interactions.by_name
        bedrock = b["bedrock"].default
        gateway = b["end_gateway"].default
        changes = (
            (gx, gy - 1, gz, bedrock, False),
            (gx, gy - 2, gz, bedrock, False),
            (gx + 1, gy - 1, gz, bedrock, False),
            (gx - 1, gy - 1, gz, bedrock, False),
            (gx, gy + 1, gz, bedrock, False),
            (gx, gy + 2, gz, bedrock, False),
            (gx + 1, gy + 1, gz, bedrock, False),
            (gx - 1, gy + 1, gz, bedrock, False),
            (gx, gy, gz, gateway, False),
        )
        world.set_blocks(changes)
        await broadcast_changes(world, {(x, y, z): st for x, y, z, st, _ in changes})
        self._gateways[world] = (gx, gy, gz)

    async def _teleport_outer_end(self, player, world) -> None:
        gen = getattr(world, "generator", None)
        tx, ty, tz = 320.5, 64.0, 0.5
        if isinstance(gen, EndGenerator):
            found = False
            for wx in range(240, 480, 4):
                for wz in range(-64, 65, 4):
                    _, top, _ = gen._column(wx, wz)
                    if top >= 35:
                        tx, ty, tz = wx + 0.5, float(top + 1), wz + 0.5
                        found = True
                        break
                if found:
                    break
        await world.chunks_async(((int(tx) // 16, int(tz) // 16),))
        await player.teleport(tx, ty, tz, *player.rotation)
        await broadcast_block_sound(world, (int(tx), int(ty), int(tz)), ("minecraft:entity.enderman.teleport", 8, 1.0, 1.0, 32.0))

    async def _check_dragon_respawn(self, world) -> bool:
        if any(dst.instance is world and not ent.dead for ent, dst in self._dragons.items()):
            return False
        fx, fy, fz = self._exit_portal_anchor(world)
        needed = ((fx + 3, fy + 1, fz), (fx - 3, fy + 1, fz), (fx, fy + 1, fz + 3), (fx, fy + 1, fz - 3))
        found: list[_EndCrystal] = []
        for nx, ny, nz in needed:
            match = next(
                (
                    c
                    for c in self._crystals.values()
                    if c.instance is world and math.floor(c.x) == nx and math.floor(c.y) == ny and math.floor(c.z) == nz
                ),
                None,
            )
            if match is None:
                return False
            found.append(match)
        # Ritual complete: remove the 4 rim crystals, deactivate portal, restore spire crystals & respawn dragon
        for c in found:
            self._crystals.pop(c.entity_id, None)
            rm = RemoveEntities((c.entity_id,))
            for v in tuple(c.viewers):
                await self._send_to(v, rm)
            c.viewers.clear()
        await self._build_exit_portal(world, active_portal=False, with_egg=False)
        gen = getattr(world, "generator", None)
        if isinstance(gen, EndGenerator):
            self._spawn_spire_crystals(world, gen)
        self.spawn_ender_dragon(world)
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
    def _on_player_enter(self, event) -> None:
        player = event.player
        world = player.instance
        if world is None or not self._active:
            return
        self._ensure_end_fight(world)
        for st in tuple(self._dragons.values()) + tuple(self._withers.values()):
            if st.instance is world and player not in st.viewers and math.dist(player.position, st.entity.position) <= 128.0:
                title = "Ender Dragon" if isinstance(st, _DragonState) else "Wither"
                color = BossBar.COLOR_PINK if isinstance(st, _DragonState) else BossBar.COLOR_PURPLE
                flags = BossBar.FLAG_DRAGON_BAR if isinstance(st, _DragonState) else BossBar.FLAG_DARKEN_SKY
                frac = max(0.0, min(1.0, st.entity.health / st.entity.max_health))
                st.viewers.add(player)
                asyncio.ensure_future(self._send_to(player, BossBar(st.boss_bar_uuid, BossBar.ACTION_ADD, title, frac, color, BossBar.DIV_NONE, flags)))

    async def _on_view(self, event: PlayerViewEvent) -> None:
        if not self._active:
            return
        player = event.player
        world = player.instance
        if world is None:
            return
        self._ensure_end_fight(world)
        for crystal in tuple(self._crystals.values()):
            if crystal.instance is not world:
                continue
            cx, cz = math.floor(crystal.x) // 16, math.floor(crystal.z) // 16
            if player not in crystal.viewers and player.has_chunk(cx, cz):
                pkt = SpawnEntity(crystal.entity_id, crystal.uuid, END_CRYSTAL_TYPE, crystal.x, crystal.y, crystal.z, 0, 0, object_data=1)
                if await self._send_to(player, pkt):
                    crystal.viewers.add(player)

    async def _on_player_move(self, event: PlayerPositionEvent) -> None:
        if not self._active:
            return
        player = event.player
        world = player.instance
        gw = self._gateways.get(world)
        if gw is not None:
            gx, gy, gz = gw
            if math.dist(player.position, (gx + 0.5, gy + 0.5, gz + 0.5)) <= 1.25:
                await self._teleport_outer_end(player, world)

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
            if math.dist(player.position, (crystal.x, crystal.y, crystal.z)) <= 6.5:
                event.cancelled = True
                await self.destroy_crystal(crystal, attacker=player)
            return

        # 2. Left-click Ghast Fireball -> Deflect along player look vector!
        fb = self._fireballs.get(pkt.entity_id)
        if fb is not None and fb.kind == "fireball" and fb.instance is player.instance:
            if math.dist(player.position, (fb.x, fb.y, fb.z)) <= 6.5:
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
                    await self._send_to(v, vel_pkt)

    async def _on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, pkt = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv or not player.can_interact:
            return

        if isinstance(pkt, PlayerDigging) and pkt.status == 0:
            world = player.instance
            if world is not None and self.inventory.in_view(player, pkt.location):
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
        if bname == "dragon_egg":
            event.handled = True
            await self._teleport_dragon_egg(world, pos)
            await self._send_to(player, BlockAck(pkt.sequence))
            return

        slot = 36 + inv.selected if pkt.hand == 0 else 45
        held = inv.slots[slot]
        if held is not None and held.item_id == self._end_crystal_item and bname in ("obsidian", "bedrock") and pkt.face == 1:
            event.handled = True
            try:
                if not self.inventory.reachable(player, pos):
                    return
                if world.get_block(pos[0], pos[1] + 1, pos[2]) != 0:
                    return
                cpos = (pos[0] + 0.5, float(pos[1] + 1), pos[2] + 0.5)
                if player.game_mode == 0:
                    inv.slots[slot] = held.with_count(held.count - 1) if held.count > 1 else None
                    inv.bump()
                    await self.inventory.refresh_inventory(player)
                self.spawn_crystal(world, cpos, placed_by_player=True)
                await self._check_dragon_respawn(world)
            finally:
                await self._send_to(player, BlockAck(pkt.sequence))

    # ------------------------------------------------------------------ Golem & Wither Construction
    def _clear_and_apply(self, world, positions: tuple[tuple[int, int, int], ...]) -> None:
        changes = tuple((*p, 0, False) for p in positions)
        world.set_blocks(changes)
        asyncio.ensure_future(broadcast_changes(world, {p: 0 for p in positions}))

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
            self._clear_and_apply(world, (head, (x, y - 1, z), (x, y - 2, z)))
            mob = self.entities.create(world, "snow_golem", (x + 0.5, float(y - 2), z + 0.5), max_health=4.0)
            if self.activators is not None:
                self.activators.activate(mob)
            asyncio.ensure_future(self.entities.refresh(instance=world))
            return True
        if b1 == "iron_block" and b2 == "iron_block":
            for arm_a, arm_b in (((x - 1, y - 1, z), (x + 1, y - 1, z)), ((x, y - 1, z - 1), (x, y - 1, z + 1))):
                if b.block(world.get_block(*arm_a)).name == "iron_block" and b.block(world.get_block(*arm_b)).name == "iron_block":
                    self._clear_and_apply(world, (head, (x, y - 1, z), (x, y - 2, z), arm_a, arm_b))
                    mob = self.entities.create(world, "iron_golem", (x + 0.5, float(y - 2), z + 0.5), max_health=100.0)
                    if self.activators is not None:
                        self.activators.activate(mob)
                    asyncio.ensure_future(self.entities.refresh(instance=world))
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
                    self._clear_and_apply(world, (*top_blocks, *mid_blocks, foot))
                    self.spawn_wither(world, (cx + 0.5, float(y - 2), cz + 0.5))
                    return True
        return False

    # ------------------------------------------------------------------ Death Rewards & Cleanup
    async def _award_big_xp(self, world, pos: tuple[float, float, float], total: int) -> None:
        if self.experience is None or not self.experience._active or total <= 0:
            return
        values = []
        rem = total
        while rem > 0 and len(values) < 20:
            chunk = min(rem, max(50, total // 10))
            values.append(chunk)
            rem -= chunk
        try:
            batch = self.experience.reserve(world, tuple(values), pos, exact_values=True)
            batch.commit()
            await batch.publish()
        except (MemoryError, ValueError):
            pass

    async def _on_entity_death(self, event: EntityDeathEvent) -> None:
        ent = event.entity
        if ent in self._dragons:
            dst = self._dragons.pop(ent)
            for v in tuple(dst.viewers):
                await self._send_to(v, BossBar(dst.boss_bar_uuid, BossBar.ACTION_REMOVE))
            dst.viewers.clear()
            first = dst.instance not in self._dragon_killed_once
            self._dragon_killed_once.add(dst.instance)
            for v in tuple(dst.instance.players):
                if v.connection.play_joined and not v.connection.closing:
                    await self._send_to(v, NamedSound("minecraft:entity.ender_dragon.death", 6, ent.position, 4.0, 1.0))
            await self._award_big_xp(dst.instance, ent.position, 12000 if first else 500)
            await self._build_exit_portal(dst.instance, active_portal=True, with_egg=first)
            await self._spawn_gateway(dst.instance)
            return

        if ent in self._withers:
            wst = self._withers.pop(ent)
            for v in tuple(wst.viewers):
                await self._send_to(v, BossBar(wst.boss_bar_uuid, BossBar.ACTION_REMOVE))
            wst.viewers.clear()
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

    async def _step_dragons(self) -> None:
        for ent, dst in tuple(self._dragons.items()):
            world = dst.instance
            if not self.entities.contains(ent) or ent.dead or self.server.instances.get(world.name) is not world:
                self._dragons.pop(ent, None)
                for v in tuple(dst.viewers):
                    await self._send_to(v, BossBar(dst.boss_bar_uuid, BossBar.ACTION_REMOVE))
                continue

            # Nearest active End Crystal healing (+1 HP every 10 ticks)
            nearest_c = None
            best_c_d2 = 32.0 * 32.0
            for c in self._crystals.values():
                if c.instance is world:
                    d2 = sum((a - b) ** 2 for a, b in zip(ent.position, (c.x, c.y, c.z)))
                    if d2 < best_c_d2:
                        best_c_d2 = d2
                        nearest_c = c
            dst.heal_cd -= 1
            if nearest_c is not None and dst.heal_cd <= 0:
                dst.heal_cd = 10
                if ent.health < ent.max_health:
                    await self.entities.heal(ent, 1.0)

            dst.phase_ticks += 1
            if dst.phase == "orbit" and dst.phase_ticks >= 120:
                dst.phase, dst.phase_ticks = "strafe", 0
            elif dst.phase == "strafe" and dst.phase_ticks >= 80:
                dst.phase, dst.phase_ticks = "charge", 0
            elif dst.phase == "charge" and dst.phase_ticks >= 60:
                dst.phase, dst.phase_ticks = "perch", 0
            elif dst.phase == "perch" and dst.phase_ticks >= 80:
                dst.phase, dst.phase_ticks = "orbit", 0

            players = [
                p
                for p in world.players
                if p.instance is world and p.connection.play_joined and not p.connection.closing and p.game_mode in (0, 2)
            ]
            target = min(players, key=lambda p: sum((a - b) ** 2 for a, b in zip(p.position, ent.position)), default=None)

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

            # Sync health BossBar
            frac = max(0.0, min(1.0, ent.health / ent.max_health))
            hb = BossBar(dst.boss_bar_uuid, BossBar.ACTION_UPDATE_HEALTH, health=frac)
            for v in tuple(dst.viewers):
                if v.instance is not world or v.connection.closing:
                    dst.viewers.discard(v)
                    await self._send_to(v, BossBar(dst.boss_bar_uuid, BossBar.ACTION_REMOVE))
                else:
                    await self._send_to(v, hb)

    async def _step_withers(self) -> None:
        for ent, wst in tuple(self._withers.items()):
            world = wst.instance
            if not self.entities.contains(ent) or ent.dead or self.server.instances.get(world.name) is not world:
                self._withers.pop(ent, None)
                for v in tuple(wst.viewers):
                    await self._send_to(v, BossBar(wst.boss_bar_uuid, BossBar.ACTION_REMOVE))
                continue

            if wst.charge_ticks > 0:
                wst.charge_ticks -= 1
                frac = max(0.0, min(1.0, 1.0 - wst.charge_ticks / 80.0))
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
                frac = max(0.0, min(1.0, ent.health / ent.max_health))

                players = [
                    p
                    for p in world.players
                    if p.instance is world and p.connection.play_joined and not p.connection.closing and p.game_mode in (0, 2)
                ]
                target = min(players, key=lambda p: sum((a - b) ** 2 for a, b in zip(p.position, ent.position)), default=None)
                if target is not None:
                    ex, ey, ez = ent.position
                    tx, ty, tz = target.position[0], target.position[1] + 5.0, target.position[2]
                    dist = max(0.1, math.dist(ent.position, (tx, ty, tz)))
                    if dist > 4.0:
                        await self.entities.move(ent, (ex + (tx - ex) / dist * 0.22, ey + (ty - ey) / dist * 0.18, ez + (tz - ez) / dist * 0.22))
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

            hb = BossBar(wst.boss_bar_uuid, BossBar.ACTION_UPDATE_HEALTH, health=frac)
            for v in tuple(wst.viewers):
                if v.instance is not world or v.connection.closing:
                    wst.viewers.discard(v)
                    await self._send_to(v, BossBar(wst.boss_bar_uuid, BossBar.ACTION_REMOVE))
                else:
                    await self._send_to(v, hb)

    async def _step_fireballs(self) -> None:
        for eid, fb in tuple(self._fireballs.items()):
            world = fb.instance
            if self.server.instances.get(world.name) is not world:
                self._fireballs.pop(eid, None)
                continue
            fb.age += 1
            nx, ny, nz = fb.x + fb.vx, fb.y + fb.vy, fb.z + fb.vz
            e = world.encoder
            if fb.age > 200 or not (e.min_y <= ny < e.min_y + e.height and abs(nx) < 30_000_000 and abs(nz) < 30_000_000):
                self._fireballs.pop(eid, None)
                rm = RemoveEntities((eid,))
                for v in tuple(fb.viewers):
                    await self._send_to(v, rm)
                fb.viewers.clear()
                continue

            hit_pos = None
            hit_actor = None
            # Check players & entities along segment
            for actor in tuple(world.players) + tuple(self.entities.entities):
                if actor.instance is not world or actor.entity_id == fb.shooter_id:
                    continue
                if hasattr(actor, "game_mode") and (actor.game_mode == 3 or actor.connection.closing or not actor.connection.play_joined):
                    continue
                if getattr(actor, "dead", False):
                    continue
                ax, ay, az = actor.position
                half = 0.55 if hasattr(actor, "game_mode") else max(0.5, actor.width * 0.55)
                h = 1.9 if hasattr(actor, "game_mode") else max(0.8, actor.height)
                if abs(nx - ax) <= half and abs(nz - az) <= half and ay <= ny <= ay + h:
                    hit_actor = actor
                    hit_pos = (nx, ny, nz)
                    break

            if hit_pos is None:
                bx, by, bz = math.floor(nx), math.floor(ny), math.floor(nz)
                st = world.get_block(bx, by, bz)
                if st != 0 and self._interactions.block(st).name not in ("water", "lava"):
                    hit_pos = (nx, ny, nz)

            if hit_pos is not None:
                self._fireballs.pop(eid, None)
                rm = RemoveEntities((eid,))
                for v in tuple(fb.viewers):
                    await self._send_to(v, rm)
                fb.viewers.clear()
                await self._impact_fireball(fb, hit_pos, hit_actor)
                continue

            fb.x, fb.y, fb.z = nx, ny, nz
            sync_pkt = EntityPositionSync(eid, fb.x, fb.y, fb.z, 0.0, 0.0, False, fb.vx, fb.vy, fb.vz)
            for v in tuple(fb.viewers):
                if v.instance is world and not v.connection.closing:
                    await self._send_to(v, sync_pkt)

    async def _impact_fireball(self, fb: _Fireball, pos: tuple[float, float, float], hit_actor) -> None:
        world = fb.instance
        hx, hy, hz = pos
        if fb.kind == "small_fireball":
            if hit_actor is not None:
                if hasattr(hit_actor, "game_mode"):
                    await self.vitals.damage(hit_actor, 5.0, damage_type="minecraft:fireball", attacker=fb.shooter)
                    if self.fire is not None and self.fire._active:
                        await self.fire.ignite(hit_actor, 5.0)
                else:
                    await self.entities.damage(hit_actor, 5.0, damage_type="minecraft:fireball", attacker=fb.shooter)
            bx, by, bz = math.floor(hx), math.floor(hy), math.floor(hz)
            above = (bx, by + 1, bz)
            if world.get_block(*above) == 0:
                fire_phys = self.server.service("fire_physics") if self.server is not None else None
                if fire_phys is not None and fire_phys._active:
                    fst = fire_phys.compute_fire_state(world, above, age=0)
                    if fst != 0:
                        world.set_blocks(((*above, fst, False),))
                        await broadcast_changes(world, {above: fst})
        elif fb.kind == "fireball":
            # Deflected Ghast fireball deals instant lethal damage if it strikes a Ghast!
            if hit_actor is not None and not hasattr(hit_actor, "game_mode") and hit_actor.kind.name == "ghast":
                await self.entities.damage(hit_actor, 1000.0, damage_type="minecraft:fireball", attacker=fb.shooter)
            elif hit_actor is not None and hasattr(hit_actor, "game_mode"):
                await self.vitals.damage(hit_actor, 6.0, damage_type="minecraft:fireball", attacker=fb.shooter)
            if self.explosions is not None and self.explosions._active:
                try:
                    await self.explosions.explode(world, pos, radius=1.5)
                except (ValueError, MemoryError):
                    pass
        elif fb.kind == "wither_skull":
            if hit_actor is not None:
                if hasattr(hit_actor, "game_mode"):
                    await self.vitals.damage(hit_actor, 8.0, damage_type="minecraft:wither_skull", attacker=fb.shooter)
                    if self.effects is not None and self.effects._active and self._wither_effect_id >= 0:
                        await self.effects.apply(hit_actor, self._wither_effect_id, amplifier=1, duration=200)
                else:
                    await self.entities.damage(hit_actor, 8.0, damage_type="minecraft:wither_skull", attacker=fb.shooter)
            if self.explosions is not None and self.explosions._active:
                try:
                    await self.explosions.explode(world, pos, radius=1.5)
                except (ValueError, MemoryError):
                    pass
        elif fb.kind == "dragon_fireball":
            for actor in tuple(world.players):
                if actor.instance is world and actor.game_mode in (0, 2) and math.dist(actor.position, pos) <= 4.0:
                    await self.vitals.damage(actor, 6.0, damage_type="minecraft:dragon_breath", attacker=fb.shooter)

    async def close(self) -> None:
        self._active = False
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        for st in tuple(self._dragons.values()) + tuple(self._withers.values()):
            rm_bar = BossBar(st.boss_bar_uuid, BossBar.ACTION_REMOVE)
            for v in tuple(st.viewers):
                await self._send_to(v, rm_bar)
            st.viewers.clear()
        for obj in tuple(self._crystals.values()) + tuple(self._fireballs.values()):
            rm = RemoveEntities((obj.entity_id,))
            for v in tuple(obj.viewers):
                await self._send_to(v, rm)
            obj.viewers.clear()
        self._clear()
