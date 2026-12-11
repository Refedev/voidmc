"""Opt-in Special Combat & Mobility Gear: Elytra, Firework Rockets, and Tridents (Riptide/Loyalty/Channeling/Impaling)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time
import uuid as uuid_lib

from ..events import (
    InventoryChangeEvent,
    InventoryPacketEvent,
    PacketReceiveEvent,
    PlayerDeathEvent,
    PlayerFlagsEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldChangedEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..interaction_data import interaction_data
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import (
    EntityMetadata,
    EntityPositionSync,
    EntityVelocity,
    RemoveEntities,
    SpawnEntity,
    angle_byte,
)
from ..protocol.packets.gameplay import BlockAck, ItemStack, PlayerAction, PlayerDigging, UseItem, UseItemOn
from ..protocol.packets.vitals import EntityStatus
from ..protocol.state import State
from ..world.arrow_physics import arrow_rotation
from ..world.durability import damage_stack
from ..world.weather_climate import WORLD_SURFACE, column_height
from .inventory import copy_inventory, prepare_drops, snapshot
from .item_damage import publish_equipment_damage

FIREWORK_ROCKET_TYPE = 53
TRIDENT_TYPE = 135

_AQUATIC_MOBS = frozenset((
    "axolotl", "cod", "dolphin", "elder_guardian", "glow_squid", "guardian",
    "nautilus", "pufferfish", "salmon", "squid", "tadpole", "tropical_fish",
    "turtle", "zombie_nautilus",
))


@dataclass(slots=True)
class _GlideState:
    player: object
    instance: object
    last_pos: tuple[float, float, float]
    last_speed: float = 0.0
    next_wear_at: float = 0.0


@dataclass(slots=True)
class _SpinState:
    player: object
    instance: object
    expires_at: float
    impaling: int
    hit_ids: set = field(default_factory=set)


@dataclass(slots=True)
class _TridentCharge:
    player: object
    slot: int
    hand: int
    item: ItemStack
    started_at: float


@dataclass(slots=True)
class _FireworkEntity:
    entity_id: int
    uuid: uuid_lib.UUID
    instance: object
    stack: ItemStack
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    age: int = 0
    max_age: int = 20
    shooter: object = None
    attached_player: object = None
    shot_at_angle: bool = False
    viewers: set = field(default_factory=set)


@dataclass(slots=True)
class _ThrownTrident:
    entity_id: int
    uuid: uuid_lib.UUID
    instance: object
    owner_uuid: object
    owner_id: int
    stack: ItemStack
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    yaw: float
    pitch: float
    loyalty: int = 0
    channeling: bool = False
    impaling: int = 0
    foil: bool = False
    in_ground: bool = False
    returning: bool = False
    hit_entity: bool = False
    age: int = 0
    return_tick: int = 0
    viewers: set = field(default_factory=set)


def _look_vector(yaw_deg: float, pitch_deg: float) -> tuple[float, float, float]:
    yr = math.radians(yaw_deg)
    pr = math.radians(pitch_deg)
    cp = math.cos(pr)
    return (-math.sin(yr) * cp, -math.sin(pr), math.cos(yr) * cp)


class SpecialGearModule:
    """Zero-idle-task Elytra flight, Firework Rockets, and Trident throwing/Riptide/Loyalty/Channeling."""

    def __init__(
        self,
        inventory,
        vitals,
        *,
        entities=None,
        items=None,
        precipitation=None,
        lightning=None,
        weather=None,
        max_projectiles: int = 128,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.vitals = vitals
        self.entities = entities
        self.items = items
        self.precipitation = precipitation
        self.lightning = lightning
        self.weather = weather
        self.max_projectiles = max_projectiles
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None

        self._elytra_id = -1
        self._elytra_max = 432
        self._firework_id = -1
        self._trident_id = -1
        self._trident_max = 250
        self._enchs: dict[str, int] = {}

        self._gliding: dict[object, _GlideState] = {}
        self._spins: dict[object, _SpinState] = {}
        self._charges: dict[object, _TridentCharge] = {}
        self._rockets: dict[int, _FireworkEntity] = {}
        self._tridents: dict[int, _ThrownTrident] = {}
        self._worker = None

    def setup(self, context) -> None:
        server = context.server
        if self._active or hasattr(server, "_special_gear"):
            raise ValueError("only one SpecialGearModule may be installed")
        inv_ctx = getattr(self.inventory, "_context", None)
        if inv_ctx is None or inv_ctx._closed or inv_ctx.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if not self.vitals._active or self.vitals.server is not server:
            raise ValueError("install matching VitalsModule first")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        gd = game_data()

        def _try(name: str) -> int:
            try:
                return gd.item_id(name)
            except ValueError:
                return -1

        self._elytra_id = _try("elytra")
        if self._elytra_id >= 0:
            self._elytra_max = gd.item_info(self._elytra_id)[0]
        self._firework_id = _try("firework_rocket")
        self._trident_id = _try("trident")
        if self._trident_id >= 0:
            self._trident_max = gd.item_info(self._trident_id)[0]
        for name in ("unbreaking", "riptide", "loyalty", "channeling", "impaling"):
            try:
                self._enchs[name] = server.registries.index_of("minecraft:enchantment", f"minecraft:{name}")
            except KeyError:
                self._enchs[name] = -1

        server._special_gear = self
        context.provide("special_gear", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(inv_ctx.add_async_cleanup(context.aclose))
        context.add_cleanup(self.vitals._context.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        context.on(PacketReceiveEvent, self.on_raw_packet, priority=-62)
        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-33)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(PlayerPositionEvent, self.on_player_position, priority=15)
        context.on(PlayerViewEvent, self.on_view)
        context.on(PlayerWorldChangedEvent, self.on_world_changed)
        context.on(PlayerDeathEvent, self.on_player_reset)
        context.on(PlayerLeaveEvent, self.on_player_reset)
        context.on(PlayerWorldResetEvent, self.on_player_reset)

    def _clear(self) -> None:
        self._active = False
        if self.server is not None and getattr(self.server, "_special_gear", None) is self:
            delattr(self.server, "_special_gear")
        self._gliding.clear()
        self._spins.clear()
        self._charges.clear()
        self._rockets.clear()
        self._tridents.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, inst) -> None:
        for p, g in tuple(self._gliding.items()):
            if g.instance is inst:
                self._gliding.pop(p, None)
        for p, s in tuple(self._spins.items()):
            if s.instance is inst:
                self._spins.pop(p, None)
        for eid, rk in tuple(self._rockets.items()):
            if rk.instance is inst:
                self._rockets.pop(eid, None)
        for eid, tr in tuple(self._tridents.items()):
            if tr.instance is inst:
                self._tridents.pop(eid, None)

    def _has_work(self) -> bool:
        return bool(self._gliding or self._spins or self._rockets or self._tridents)

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._has_work() and self._worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="voidmc-special-gear")
        self._worker.add_done_callback(lambda t: setattr(self, "_worker", None) if self._worker is t else None)

    async def _run(self) -> None:
        try:
            while self._active and self._has_work():
                t0 = self.clock()
                await self.step()
                if self._active and self._has_work():
                    await asyncio.sleep(max(0.0, 0.05 - (self.clock() - t0)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    async def _send_to(self, player, pkt) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(pkt), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return False

    async def _broadcast_sound(self, inst, pos, name: str, cat: int = 7, vol: float = 1.0, pitch: float = 1.0, radius: float = 16.0) -> None:
        pkt = NamedSound(name, cat, pos, vol, pitch)
        r2 = radius * radius
        for p in tuple(inst.players):
            if p.connection.play_joined and not p.connection.closing:
                if sum((a - b) ** 2 for a, b in zip(p.position, pos)) <= r2:
                    await self._send_to(p, pkt)

    @staticmethod
    def _ench(stack: ItemStack, ench_id: int) -> int:
        if ench_id < 0:
            return 0
        best = 0
        for eid, lvl in stack.enchantments:
            if eid == ench_id and lvl > best:
                best = lvl
        return best

    def flags(self, player) -> int:
        return 0x80 if player in self._gliding else 0

    def is_fall_flying(self, player) -> bool:
        return player in self._gliding

    def is_spin_attacking(self, player) -> bool:
        spin = self._spins.get(player)
        return spin is not None and self.clock() < spin.expires_at

    def _can_elytra_glide(self, player) -> bool:
        if not self._active or player.game_mode == 3 or not self.vitals.can_act(player):
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None or player.on_ground:
            return False
        chest = inv.slots[6]
        if chest is None or chest.item_id != self._elytra_id or chest.damage >= max(1, self._elytra_max - 1):
            return False
        motion = getattr(self.server, "_player_motion", None)
        if motion is not None:
            st = motion._states.get(player)
            if st is not None and st.flying:
                return False
            if motion._water(player, player.position, 0.9):
                return False
        return True

    async def _set_gliding(self, player, enabled: bool) -> None:
        was = player in self._gliding
        if enabled == was:
            return
        if enabled:
            self._gliding[player] = _GlideState(player, player.instance, player.position, 0.0, self.clock() + 1.0)
            self._ensure_worker()
        else:
            self._gliding.pop(player, None)
        if self.server.events.has(PlayerFlagsEvent):
            await self.server.events.emit(PlayerFlagsEvent(player))
        await self._send_self_shared_flags(player)

    async def _send_self_shared_flags(self, player) -> None:
        flags = 0x80 if player in self._gliding else 0
        motion = getattr(self.server, "_player_motion", None)
        if motion is not None:
            st = motion._states.get(player)
            if st is not None:
                if st.crouching:
                    flags |= 2
                if st.sprinting:
                    flags |= 8
        pose = 1 if player in self._gliding else (4 if self.is_spin_attacking(player) else 0)
        await self._send_to(player, EntityMetadata(player.entity_id, ((0, 0, flags if flags < 128 else flags - 256), (6, 20, pose))))

    async def _stop_spin(self, player) -> None:
        if self._spins.pop(player, None) is not None:
            await self._send_to(player, EntityMetadata(player.entity_id, ((8, 0, 0), (6, 20, 0))))
            if self.server.events.has(PlayerFlagsEvent):
                await self.server.events.emit(PlayerFlagsEvent(player))

    async def launch_firework(
        self,
        instance,
        pos: tuple[float, float, float],
        vel: tuple[float, float, float],
        stack: ItemStack,
        *,
        shooter=None,
        attached_player=None,
        shot_at_angle: bool = False,
    ) -> int | None:
        if not self._active or len(self._rockets) >= self.max_projectiles:
            return None
        fw = stack.fireworks
        flight = fw[0] if fw is not None else 1
        max_age = (flight * 10 + 10) if attached_player is not None else ((flight + 1) * 10 + self.rng.randrange(13))
        if shot_at_angle:
            max_age = max(15, (flight + 1) * 12)
        eid = self.server.next_entity_id()
        rk = _FireworkEntity(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            instance=instance,
            stack=stack.with_count(1),
            x=float(pos[0]),
            y=float(pos[1]),
            z=float(pos[2]),
            vx=float(vel[0]),
            vy=float(vel[1]),
            vz=float(vel[2]),
            max_age=max_age,
            shooter=shooter,
            attached_player=attached_player,
            shot_at_angle=shot_at_angle,
        )
        self._rockets[eid] = rk
        await self._sync_rocket(rk)
        await self._broadcast_sound(instance, pos, "minecraft:entity.firework_rocket.launch", 7, 3.0, 1.0, 32.0)
        self._ensure_worker()
        return eid

    async def _sync_rocket(self, rk: _FireworkEntity) -> None:
        inst = rk.instance
        cx, cz = math.floor(rk.x) // 16, math.floor(rk.z) // 16
        spawn_pkt = SpawnEntity(rk.entity_id, rk.uuid, FIREWORK_ROCKET_TYPE, rk.x, rk.y, rk.z, 0, 0, (rk.vx, rk.vy, rk.vz), 0)
        attached_id = rk.attached_player.entity_id if rk.attached_player is not None else None
        meta_pkt = EntityMetadata(rk.entity_id, (
            (8, 7, rk.stack),
            (9, 19, attached_id),
            (10, 8, rk.shot_at_angle),
        ))
        for p in tuple(inst.players):
            if not p.connection.play_joined or p.connection.closing:
                rk.viewers.discard(p)
                continue
            vis = p.has_chunk(cx, cz) and sum((a - b) ** 2 for a, b in zip(p.position, (rk.x, rk.y, rk.z))) <= 64 * 64
            if vis and p not in rk.viewers:
                if await self._send_to(p, spawn_pkt) and await self._send_to(p, meta_pkt):
                    rk.viewers.add(p)
            elif not vis and p in rk.viewers:
                rk.viewers.discard(p)
                await self._send_to(p, RemoveEntities((rk.entity_id,)))

    async def _detonate_rocket(self, rk: _FireworkEntity) -> None:
        self._rockets.pop(rk.entity_id, None)
        inst = rk.instance
        pos = (rk.x, rk.y, rk.z)
        status = EntityStatus(rk.entity_id, 17)
        rm = RemoveEntities((rk.entity_id,))
        for p in tuple(rk.viewers):
            await self._send_to(p, status)
            await self._send_to(p, rm)
        rk.viewers.clear()
        await self._broadcast_sound(inst, pos, "minecraft:entity.firework_rocket.blast", 7, 3.0, 1.0, 48.0)

        fw = rk.stack.fireworks
        exps = fw[1] if fw is not None else ()
        if not exps:
            return
        base_dmg = 5.0 + 2.0 * (len(exps) - 1)
        if rk.attached_player is not None and rk.attached_player.instance is inst and self.vitals.can_act(rk.attached_player):
            await self.vitals.damage(rk.attached_player, base_dmg, damage_type="minecraft:fireworks", attacker=rk.shooter)
        for p in tuple(inst.players):
            if p is rk.attached_player or not p.connection.play_joined or p.game_mode in (1, 3) or not self.vitals.can_act(p):
                continue
            d = math.dist((p.position[0], p.position[1] + 0.9, p.position[2]), pos)
            if d < 5.0:
                dmg = base_dmg * ((5.0 - d) / 5.0)
                if dmg > 0.25:
                    await self.vitals.damage(p, dmg, damage_type="minecraft:fireworks", attacker=rk.shooter)
        if self.entities is not None:
            for ent in tuple(self.entities._entities.values()):
                if ent.instance is inst and not ent.dead:
                    d = math.dist((ent.position[0], ent.position[1] + ent.height * 0.5, ent.position[2]), pos)
                    if d < 5.0:
                        dmg = base_dmg * ((5.0 - d) / 5.0)
                        if dmg > 0.25:
                            await self.entities.damage(ent, dmg, damage_type="minecraft:fireworks", attacker=rk.shooter)

    async def _sync_trident(self, tr: _ThrownTrident, *, despawn: bool = False) -> None:
        inst = tr.instance
        if despawn:
            rm = RemoveEntities((tr.entity_id,))
            for p in tuple(tr.viewers):
                await self._send_to(p, rm)
            tr.viewers.clear()
            return
        cx, cz = math.floor(tr.x) // 16, math.floor(tr.z) // 16
        spawn_pkt = SpawnEntity(
            tr.entity_id, tr.uuid, TRIDENT_TYPE, tr.x, tr.y, tr.z,
            angle_byte(tr.yaw), angle_byte(tr.pitch), (tr.vx, tr.vy, tr.vz), tr.owner_id,
        )
        meta_pkt = EntityMetadata(tr.entity_id, (
            (10, 8, tr.in_ground),
            (11, 0, min(127, tr.loyalty)),
            (12, 8, tr.foil),
        ))
        sync_pkt = EntityPositionSync(tr.entity_id, tr.x, tr.y, tr.z, tr.yaw, tr.pitch, tr.in_ground, tr.vx, tr.vy, tr.vz)
        for p in tuple(inst.players):
            if not p.connection.play_joined or p.connection.closing:
                tr.viewers.discard(p)
                continue
            vis = p.has_chunk(cx, cz) and sum((a - b) ** 2 for a, b in zip(p.position, (tr.x, tr.y, tr.z))) <= 64 * 64
            if vis and p not in tr.viewers:
                if await self._send_to(p, spawn_pkt) and await self._send_to(p, meta_pkt):
                    tr.viewers.add(p)
            elif vis and p in tr.viewers:
                await self._send_to(p, sync_pkt)
            elif not vis and p in tr.viewers:
                tr.viewers.discard(p)
                await self._send_to(p, RemoveEntities((tr.entity_id,)))

    def _is_wet(self, inst, pos) -> bool:
        bx, by, bz = math.floor(pos[0]), math.floor(pos[1]), math.floor(pos[2])
        enc = inst.encoder
        if enc.min_y <= by < enc.min_y + enc.height:
            st = inst.get_block(bx, by, bz)
            if game_data().fluid(st) and self._interactions.block(st).name != "lava":
                return True
        if self.precipitation is not None and self.precipitation.raining_at(inst, pos):
            return True
        if self.weather is not None and self.weather.snapshot(inst).raining:
            surf = column_height(inst, bx, bz, WORLD_SURFACE)
            if math.floor(pos[1]) >= surf:
                return True
        return False

    def _find_player(self, inst, owner_uuid):
        for p in tuple(inst.players):
            if p.uuid == owner_uuid and p.connection.play_joined and not p.connection.closing:
                return p
        return None

    async def _return_trident_to_owner(self, tr: _ThrownTrident, player) -> bool:
        inv = self.inventory.inventories.get(player)
        if inv is None or player.game_mode == 3:
            return False
        stack = tr.stack
        if player.game_mode == 1:
            # Creative loyalty checks if player already has trident or just removes entity
            self._tridents.pop(tr.entity_id, None)
            await self._sync_trident(tr, despawn=True)
            await self._broadcast_sound(tr.instance, player.position, "minecraft:entity.item.pickup", 8, 0.2, 1.5)
            return True
        plan = copy_inventory(inv)
        leftover = plan._merge(stack, self.inventory.pickup_targets(inv, stack), self.inventory.data)
        if leftover is not None:
            return False
        inv.slots[:] = plan.slots
        inv.bump()
        self._tridents.pop(tr.entity_id, None)
        await self._sync_trident(tr, despawn=True)
        await self._broadcast_sound(tr.instance, player.position, "minecraft:entity.item.pickup", 8, 0.2, 1.5)
        if self.inventory.menu_token(player) is not None:
            await self.inventory.refresh_inventory(player)
        else:
            await self.inventory.refresh_inventory(player)
        return True

    async def release_trident(self, player) -> bool:
        ch = self._charges.pop(player, None)
        if ch is None or not self._active:
            return False
        await self._send_to(player, EntityMetadata(player.entity_id, ((8, 0, 0),)))
        elapsed = self.clock() - ch.started_at
        if elapsed < 0.5:
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None or inv.slots[ch.slot] != ch.item or ch.item.damage >= max(1, self._trident_max - 1):
            return False

        loyalty = self._ench(ch.item, self._enchs.get("loyalty", -1))
        riptide = self._ench(ch.item, self._enchs.get("riptide", -1))
        channeling = self._ench(ch.item, self._enchs.get("channeling", -1)) > 0
        impaling = self._ench(ch.item, self._enchs.get("impaling", -1))
        unbreaking = self._enchs.get("unbreaking", -1)

        if riptide > 0:
            if not self._is_wet(player.instance, player.position):
                return False
            vx, vy, vz = _look_vector(*player.rotation)
            mag = 3.0 * ((1.0 + riptide) / 4.0)
            vel = (max(-3.9, min(3.9, vx * mag)), max(-3.9, min(3.9, vy * mag + 0.15)), max(-3.9, min(3.9, vz * mag)))
            motion = getattr(self.server, "_player_motion", None)
            if motion is not None:
                await motion.set_velocity(player, vel)
            else:
                await self._send_to(player, EntityVelocity(player.entity_id, vel))
            worn = ch.item if player.game_mode == 1 else damage_stack(ch.item, 1, self._trident_max, unbreaking, self.rng)
            if inv.slots[ch.slot] == ch.item and worn != ch.item:
                inv.slots[ch.slot] = worn
                inv.bump()
                await self.inventory.sync_player_slot(player, ch.slot)
                await publish_equipment_damage(self.inventory, player, ((ch.slot, worn is None, 48 if ch.hand else 47),))
            self._spins[player] = _SpinState(player, player.instance, self.clock() + 1.0, impaling)
            await self._send_to(player, EntityMetadata(player.entity_id, ((8, 0, 4), (6, 20, 4))))
            if self.server.events.has(PlayerFlagsEvent):
                await self.server.events.emit(PlayerFlagsEvent(player))
            await self._broadcast_sound(player.instance, player.position, f"minecraft:item.trident.riptide_{min(3, riptide)}", 7, 1.0, 1.0)
            self._ensure_worker()
            return True

        # Throw trident projectile
        if len(self._tridents) >= self.max_projectiles:
            return False
        worn = ch.item if player.game_mode == 1 else damage_stack(ch.item, 1, self._trident_max, unbreaking, self.rng)
        if worn is None:
            return False
        if player.game_mode != 1:
            inv.slots[ch.slot] = None
            inv.bump()
            await self.inventory.sync_player_slot(player, ch.slot)
        vx, vy, vz = _look_vector(*player.rotation)
        speed = 2.5
        origin = (player.position[0], player.position[1] + 1.52, player.position[2])
        vel = (vx * speed, vy * speed, vz * speed)
        yaw, pitch = arrow_rotation(vel)
        eid = self.server.next_entity_id()
        tr = _ThrownTrident(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            instance=player.instance,
            owner_uuid=player.uuid,
            owner_id=player.entity_id,
            stack=worn.with_count(1),
            x=origin[0], y=origin[1], z=origin[2],
            vx=vel[0], vy=vel[1], vz=vel[2],
            yaw=yaw, pitch=pitch,
            loyalty=loyalty,
            channeling=channeling,
            impaling=impaling,
            foil=bool(worn.enchantments),
        )
        self._tridents[eid] = tr
        await self._sync_trident(tr)
        await self._broadcast_sound(player.instance, origin, "minecraft:item.trident.throw", 7, 1.0, 1.0)
        self._ensure_worker()
        return True

    async def step(self) -> int:
        if not self._active:
            return 0
        now = self.clock()
        work = 0

        # 1. Elytra durability wear (1/s) & state sanity
        for p, g in tuple(self._gliding.items()):
            work += 1
            if not self._can_elytra_glide(p):
                await self._set_gliding(p, False)
                continue
            if now >= g.next_wear_at:
                g.next_wear_at = now + 1.0
                inv = self.inventory.inventories.get(p)
                if inv is not None and p.game_mode != 1:
                    chest = inv.slots[6]
                    if chest is not None and chest.item_id == self._elytra_id:
                        next_dmg = min(max(1, self._elytra_max - 1), chest.damage + 1)
                        # Respect Unbreaking probabilistically
                        ub = self._ench(chest, self._enchs.get("unbreaking", -1))
                        if ub <= 0 or self.rng.random() < (0.6 + 0.4 / (ub + 1)):
                            worn = chest.with_damage(next_dmg)
                            inv.slots[6] = worn
                            inv.bump()
                            await self.inventory.sync_player_slot(p, 6)
                            if worn.damage >= max(1, self._elytra_max - 1):
                                await self._set_gliding(p, False)

        # 2. Riptide spin collision
        for p, sp in tuple(self._spins.items()):
            work += 1
            if now >= sp.expires_at or not self.vitals.can_act(p) or p.instance is not sp.instance:
                await self._stop_spin(p)
                continue
            if self.entities is not None:
                px, py, pz = p.position
                for ent in tuple(self.entities._entities.values()):
                    if ent.instance is not sp.instance or ent.dead or ent.entity_id in sp.hit_ids:
                        continue
                    ex, ey, ez = ent.position
                    if abs(ex - px) <= (0.8 + ent.width * 0.5) and abs(ez - pz) <= (0.8 + ent.width * 0.5) and (ey - 0.5) <= py + 1.0 and (ey + ent.height) >= py:
                        sp.hit_ids.add(ent.entity_id)
                        dmg = 8.0 + (2.5 * sp.impaling if ent.kind.name in _AQUATIC_MOBS else 0.0)
                        await self.entities.damage(ent, dmg, damage_type="minecraft:trident", attacker=p)

        # 3. Firework rockets
        gd = game_data()
        for eid, rk in tuple(self._rockets.items()):
            work += 1
            rk.age += 1
            if rk.attached_player is not None:
                p = rk.attached_player
                if p not in self._gliding or p.instance is not rk.instance or rk.age >= rk.max_age:
                    await self._detonate_rocket(rk)
                    continue
                lx, ly, lz = _look_vector(*p.rotation)
                boost = (max(-3.5, min(3.5, lx * 1.5)), max(-3.5, min(3.5, ly * 1.5 + 0.1)), max(-3.5, min(3.5, lz * 1.5)))
                motion = getattr(self.server, "_player_motion", None)
                if motion is not None:
                    await motion.set_velocity(p, boost)
                else:
                    await self._send_to(p, EntityVelocity(p.entity_id, boost))
                rk.x, rk.y, rk.z = p.position[0], p.position[1] + 0.3, p.position[2]
                await self._sync_rocket(rk)
            else:
                if rk.shot_at_angle:
                    nx, ny, nz = rk.x + rk.vx, rk.y + rk.vy, rk.z + rk.vz
                else:
                    rk.vx *= 1.15
                    rk.vy += 0.04
                    rk.vz *= 1.15
                    nx, ny, nz = rk.x + rk.vx, rk.y + rk.vy, rk.z + rk.vz
                hit = rk.age >= rk.max_age
                enc = rk.instance.encoder
                bx, by, bz = math.floor(nx), math.floor(ny), math.floor(nz)
                if enc.min_y <= by < enc.min_y + enc.height:
                    if gd.solid(rk.instance.get_block(bx, by, bz)):
                        hit = True
                if not hit and rk.shot_at_angle and self.entities is not None:
                    for ent in tuple(self.entities._entities.values()):
                        if ent.instance is rk.instance and not ent.dead and abs(ent.position[0] - nx) <= ent.width * 0.5 + 0.25 and abs(ent.position[2] - nz) <= ent.width * 0.5 + 0.25 and ent.position[1] <= ny <= ent.position[1] + ent.height:
                            hit = True
                            break
                rk.x, rk.y, rk.z = nx, ny, nz
                if hit:
                    await self._detonate_rocket(rk)
                else:
                    await self._sync_rocket(rk)

        # 4. Thrown tridents
        for eid, tr in tuple(self._tridents.items()):
            work += 1
            tr.age += 1
            inst = tr.instance
            enc = inst.encoder
            if tr.returning:
                owner = self._find_player(inst, tr.owner_uuid)
                if owner is None:
                    if self.items is not None and self.items._active:
                        await self.items.spawn(inst, tr.stack, (tr.x, max(enc.min_y + 1, tr.y), tr.z))
                    self._tridents.pop(eid, None)
                    await self._sync_trident(tr, despawn=True)
                    continue
                if tr.return_tick == 0:
                    await self._broadcast_sound(inst, (tr.x, tr.y, tr.z), "minecraft:item.trident.return", 7, 1.0, 1.0)
                tr.return_tick += 1
                tx, ty, tz = owner.position[0], owner.position[1] + 1.2, owner.position[2]
                dx, dy, dz = tx - tr.x, ty - tr.y, tz - tr.z
                dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                if dist < 1.5:
                    if await self._return_trident_to_owner(tr, owner):
                        continue
                if dist > 1e-4:
                    accel = 0.05 * tr.loyalty
                    tr.vx = tr.vx * 0.95 + (dx / dist) * accel
                    tr.vy = tr.vy * 0.95 + (dy / dist) * accel
                    tr.vz = tr.vz * 0.95 + (dz / dist) * accel
                    tr.x += tr.vx + (dx / dist) * (0.25 * tr.loyalty)
                    tr.y += tr.vy + (dy / dist) * (0.25 * tr.loyalty)
                    tr.z += tr.vz + (dz / dist) * (0.25 * tr.loyalty)
                await self._sync_trident(tr)
                continue

            if tr.in_ground:
                if tr.loyalty > 0:
                    tr.returning = True
                    tr.in_ground = False
                    await self._sync_trident(tr)
                    continue
                owner = self._find_player(inst, tr.owner_uuid)
                if owner is not None and math.dist(owner.position, (tr.x, tr.y, tr.z)) < 1.5:
                    if await self._return_trident_to_owner(tr, owner):
                        continue
                if tr.age >= 1200:
                    self._tridents.pop(eid, None)
                    await self._sync_trident(tr, despawn=True)
                continue

            if tr.y < enc.min_y + 1:
                if tr.loyalty > 0:
                    tr.returning = True
                    await self._sync_trident(tr)
                elif tr.y < enc.min_y - 64:
                    self._tridents.pop(eid, None)
                    await self._sync_trident(tr, despawn=True)
                continue

            nx, ny, nz = tr.x + tr.vx, tr.y + tr.vy, tr.z + tr.vz
            hit_target = None
            if not tr.hit_entity:
                for p in tuple(inst.players):
                    if (p.entity_id == tr.owner_id and tr.age < 3) or not self.vitals.can_act(p) or p.game_mode == 3:
                        continue
                    px, py, pz = p.position
                    if abs(px - nx) <= 0.55 and abs(pz - nz) <= 0.55 and py <= ny <= py + 1.85:
                        hit_target = ("player", p)
                        break
                if hit_target is None and self.entities is not None:
                    for ent in tuple(self.entities._entities.values()):
                        if ent.instance is not inst or ent.dead:
                            continue
                        ex, ey, ez = ent.position
                        if abs(ex - nx) <= ent.width * 0.5 + 0.35 and abs(ez - nz) <= ent.width * 0.5 + 0.35 and ey <= ny <= ey + ent.height + 0.2:
                            hit_target = ("entity", ent)
                            break

            if hit_target is not None:
                kind, target = hit_target
                tr.hit_entity = True
                tr.x, tr.y, tr.z = nx, ny, nz
                attacker = self._find_player(inst, tr.owner_uuid)
                if kind == "player":
                    await self.vitals.damage(target, 8.0, damage_type="minecraft:trident", attacker=attacker)
                else:
                    dmg = 8.0 + (2.5 * tr.impaling if target.kind.name in _AQUATIC_MOBS else 0.0)
                    await self.entities.damage(target, dmg, damage_type="minecraft:trident", attacker=attacker)
                await self._broadcast_sound(inst, (nx, ny, nz), "minecraft:item.trident.hit", 7, 1.0, 1.0)
                if tr.channeling:
                    lightning = self.lightning or getattr(self.server, "_lightning", None)
                    is_thunder = (self.weather.snapshot(inst).thundering if self.weather is not None else False)
                    if lightning is not None and lightning._active and is_thunder:
                        surf = column_height(inst, math.floor(nx), math.floor(nz), WORLD_SURFACE)
                        if ny >= surf - 1:
                            await lightning.strike(inst, (nx, ny, nz))
                            await self._broadcast_sound(inst, (nx, ny, nz), "minecraft:item.trident.thunder", 7, 5.0, 1.0, 32.0)
                if tr.loyalty > 0:
                    tr.returning = True
                else:
                    tr.vx, tr.vy, tr.vz = -tr.vx * 0.1, 0.1, -tr.vz * 0.1
                await self._sync_trident(tr)
                continue

            bx, by, bz = math.floor(nx), math.floor(ny), math.floor(nz)
            if enc.min_y <= by < enc.min_y + enc.height and gd.solid(inst.get_block(bx, by, bz)):
                tr.x, tr.y, tr.z = nx, ny, nz
                tr.vx = tr.vy = tr.vz = 0.0
                if tr.loyalty > 0:
                    tr.returning = True
                else:
                    tr.in_ground = True
                await self._broadcast_sound(inst, (nx, ny, nz), "minecraft:item.trident.hit_ground", 7, 1.0, 1.0)
                await self._sync_trident(tr)
                continue

            tr.x, tr.y, tr.z = nx, ny, nz
            tr.vx *= 0.99
            tr.vy = tr.vy * 0.99 - 0.05
            tr.vz *= 0.99
            tr.yaw, tr.pitch = arrow_rotation((tr.vx, tr.vy, tr.vz))
            await self._sync_trident(tr)

        return work

    async def on_raw_packet(self, event: PacketReceiveEvent) -> None:
        if not self._active or event.cancelled:
            return
        conn = event.connection
        if conn.state is not State.PLAY or not getattr(conn, "play_joined", False):
            return
        pkt = event.packet
        if not isinstance(pkt, PlayerAction) or pkt.action != PlayerAction.START_FALL_FLYING:
            return
        player = conn.play.player
        if pkt.entity_id != player.entity_id:
            return
        if self._can_elytra_glide(player):
            await self._set_gliding(player, True)
        elif player in self._gliding:
            await self._set_gliding(player, False)

    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, p = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return

        if isinstance(p, PlayerDigging) and p.status == 5 and player in self._charges:
            event.handled = True
            try:
                await self.release_trident(player)
            finally:
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
            return

        if isinstance(p, UseItem) and p.hand in (0, 1):
            slot = 45 if p.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is None:
                return
            if item.item_id == self._firework_id and player in self._gliding:
                event.handled = True
                try:
                    if p.sequence >= 0 and all(math.isfinite(v) for v in (p.yaw, p.pitch)):
                        handler = player._handler
                        previous = handler._position_snapshot()
                        handler.yaw = p.yaw % 360 - (360 if p.yaw % 360 >= 180 else 0)
                        handler.pitch = p.pitch
                        await handler._notify_position(previous, reset_movement=False)
                    before = snapshot(inv)
                    if player.game_mode != 1:
                        inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                        inv.bump()
                        await self.inventory.sync_player_slot(player, slot)
                    if snapshot(inv) != before or player.game_mode == 1:
                        lx, ly, lz = _look_vector(*player.rotation)
                        await self.launch_firework(
                            player.instance,
                            (player.position[0], player.position[1] + 0.5, player.position[2]),
                            (lx * 1.5, ly * 1.5, lz * 1.5),
                            item,
                            shooter=player,
                            attached_player=player,
                        )
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id == self._trident_id and self.vitals.can_act(player) and self.inventory.menu_token(player) is None:
                if item.damage >= max(1, self._trident_max - 1):
                    return
                event.handled = True
                try:
                    self._charges[player] = _TridentCharge(player, slot, p.hand, item, self.clock())
                    flag = 1 | (2 if p.hand else 0)
                    await self._send_to(player, EntityMetadata(player.entity_id, ((8, 0, flag),)))
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))
                return

        if isinstance(p, UseItemOn) and p.hand in (0, 1):
            slot = 45 if p.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is not None and item.item_id == self._firework_id and self.inventory.reachable(player, p.location):
                event.handled = True
                try:
                    faces = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))
                    if 0 <= p.face < 6:
                        dx, dy, dz = faces[p.face]
                        spawn_pos = (p.location[0] + dx + 0.5, p.location[1] + dy + 0.15, p.location[2] + dz + 0.5)
                    else:
                        spawn_pos = (p.location[0] + 0.5, p.location[1] + 1.1, p.location[2] + 0.5)
                    if player.game_mode != 1:
                        inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                        inv.bump()
                        await self.inventory.sync_player_slot(player, slot)
                    vx = (self.rng.random() - 0.5) * 0.002
                    vz = (self.rng.random() - 0.5) * 0.002
                    await self.launch_firework(player.instance, spawn_pos, (vx, 0.05, vz), item, shooter=player)
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))

    async def on_inventory_change(self, event) -> None:
        player = event.player
        g = self._gliding.get(player)
        if g is not None and not self._can_elytra_glide(player):
            await self._set_gliding(player, False)
        ch = self._charges.get(player)
        if ch is not None and event.inventory.slots[ch.slot] != ch.item:
            self._charges.pop(player, None)

    async def on_player_position(self, event: PlayerPositionEvent) -> None:
        g = self._gliding.get(event.player)
        if g is None:
            return
        player = event.player
        if player.instance is not g.instance or not self._can_elytra_glide(player):
            await self._set_gliding(player, False)
            return
        cur = player.position
        dx = cur[0] - g.last_pos[0]
        dz = cur[2] - g.last_pos[2]
        h_speed = math.hypot(dx, dz)
        if g.last_speed > 0.7 and h_speed < 0.15 and self.vitals.can_act(player):
            dmg = g.last_speed * 10.0 - 3.0
            if dmg > 0.5:
                await self.vitals.damage(player, dmg, damage_type="minecraft:fly_into_wall")
        g.last_pos = cur
        g.last_speed = h_speed

    async def on_view(self, event: PlayerViewEvent) -> None:
        for rk in tuple(self._rockets.values()):
            if rk.instance is event.player.instance:
                await self._sync_rocket(rk)
        for tr in tuple(self._tridents.values()):
            if tr.instance is event.player.instance:
                await self._sync_trident(tr)

    async def on_world_changed(self, event: PlayerWorldChangedEvent) -> None:
        await self._set_gliding(event.player, False)
        await self._stop_spin(event.player)
        self._charges.pop(event.player, None)

    async def on_player_reset(self, event) -> None:
        player = event.player
        await self._set_gliding(player, False)
        await self._stop_spin(player)
        self._charges.pop(player, None)
        for rk in self._rockets.values():
            rk.viewers.discard(player)
        for tr in self._tridents.values():
            tr.viewers.discard(player)

    async def close(self) -> None:
        self._active = False
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass
        for tr in tuple(self._tridents.values()):
            await self._sync_trident(tr, despawn=True)
        for rk in tuple(self._rockets.values()):
            rm = RemoveEntities((rk.entity_id,))
            for p in tuple(rk.viewers):
                await self._send_to(p, rm)
        self._clear()


__all__ = ["SpecialGearModule"]
