"""Opt-in lazy throwable projectiles: thrown items and guided Ender Eyes."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time
import uuid as uuid_lib

from ..events import EffectApplyEvent, InventoryPacketEvent, PlayerLeaveEvent, PlayerViewEvent, PlayerWorldResetEvent
from ..interaction_data import interaction_data
from ..potions import POTION_CONTENTS, INVERTED_HEALING, cloud_contents, matches_potion, potion_effects
from ..protocol.packets.effects import NamedSound, SetCooldown
from ..protocol.packets.entities import EntityMetadata, EntityPositionSync, RemoveEntities, SpawnEntity
from ..protocol.packets.gameplay import BlockAck, ItemStack, LevelEvent, UseItem
from ..statistics import award_stat
from ..world.block_ray import BlockRay
from ..world.ender_eye import fly, signal_target
from .block_interaction import publish_changes
from .projectile_view import publish_motion, sync_projectile

SNOWBALL_TYPE = 120
EGG_TYPE = 39
ENDER_PEARL_TYPE = 44
EXPERIENCE_BOTTLE_TYPE = 48
SPLASH_POTION_TYPE = 105
LINGERING_POTION_TYPE = 106
WIND_CHARGE_TYPE = 143
EYE_OF_ENDER_TYPE = 50

def _splash_scale(hit, position, width, height, margin):
    # 26.1 ThrownSplashPotion uses the moved bottle AABB, not the target center.
    x, y, z = position
    hx, hy, hz = hit
    reach = .125 + width * .5
    dx, dz = abs(x-hx) - reach, abs(z-hz) - reach
    dy = max(y-hy-.25, hy-y-height)
    if dx >= 4 or dz >= 4 or dy >= 2:
        return 0.
    distance = math.hypot(max(0., dx-margin), max(0., dy-margin), max(0., dz-margin))
    return max(0., 1. - distance * .25)


def _scaled_effects(entries, scale):
    for effect, amp, duration, flags in entries:
        if duration == -1:
            yield effect, amp, duration, flags
        elif duration > 0:
            ticks = int(duration * scale + .5)
            if ticks > 20:
                yield effect, amp, ticks, flags


@dataclass(slots=True)
class _Projectile:
    entity_id: int
    uuid: uuid_lib.UUID
    kind: str  # "snowball", "egg", "ender_pearl", "experience_bottle", "splash_potion", "lingering_potion", "wind_charge"
    entity_type: int
    instance: object
    thrower: object
    thrower_id: int
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    gravity: float
    age: int = 0
    potion_payload: bytes | None = None
    viewers: set = field(default_factory=set)

    @property
    def owner_id(self):
        return self.thrower_id


@dataclass(slots=True, kw_only=True)
class _Eye(_Projectile):
    target: tuple
    stack: ItemStack
    survives: bool
    drop: object
    ready: bool = False


@dataclass(slots=True)
class _Cloud:
    # 26.1 AreaEffectCloud, see tools/CheckPotionCloud.java.
    entity_type = 3
    owner_id = 0
    vx = vy = vz = 0.
    entity_id: int
    instance: object
    thrower: object
    x: float
    y: float
    z: float
    timed: tuple
    instant: tuple
    color: int
    uuid: uuid_lib.UUID = field(default_factory=uuid_lib.uuid4)
    radius: float = 3.
    age: int = 0
    viewers: set = field(default_factory=set)
    retry: dict = field(default_factory=dict)

    def spawn_metadata(self):
        return EntityMetadata(self.entity_id, ((8, 3, self.radius), (9, 8, self.age < 10),
                                               (10, 16, self.color)))

    def touches(self, actor, height):
        x, y, z = actor.position
        return (actor.instance is self.instance and actor.entity_id not in self.retry
                and y < self.y + .5 and y + height > self.y
                and (x-self.x)**2 + (z-self.z)**2 <= self.radius**2)


class ThrowablesModule:
    """Lazy 20 Hz projectile worker (only active while projectiles are in flight)."""

    def __init__(
        self,
        inventory,
        vitals,
        *,
        entities=None,
        experience=None,
        activators=None,
        max_projectiles: int = 128,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.vitals = vitals
        self.entities = entities
        self.experience = experience
        self.activators = activators
        if type(max_projectiles) is not int or not 0 <= max_projectiles <= 4096:
            raise ValueError("max_projectiles must be 0..4096")
        self.max_projectiles = max_projectiles
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)

        self._context = None
        self._active = False
        self._interactions = None
        self._item_kinds: dict[int, tuple[str, int, float, str]] = {}
        self._by_name = {}
        self._ender_eye_id: int = -1
        self._pearl_cooldowns: dict[object, float] = {}
        self._wind_cooldowns: dict[object, float] = {}
        self._projectiles: dict[int, _Projectile | _Cloud] = {}
        self._worker = None

    def setup(self, context) -> None:
        server = context.server
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if not self.vitals._active or self.vitals.server is not server:
            raise ValueError("install matching VitalsModule first")
        self._context = context
        self._active = True
        self._interactions = interaction_data()
        self._eye_ray = BlockRay()
        gdata = self.inventory.data

        specs = (
            ("snowball", SNOWBALL_TYPE, 0.03, "minecraft:entity.snowball.throw"),
            ("egg", EGG_TYPE, 0.03, "minecraft:entity.egg.throw"),
            ("ender_pearl", ENDER_PEARL_TYPE, 0.03, "minecraft:entity.ender_pearl.throw"),
            ("experience_bottle", EXPERIENCE_BOTTLE_TYPE, 0.07, "minecraft:entity.experience_bottle.throw"),
            ("splash_potion", SPLASH_POTION_TYPE, 0.05, "minecraft:entity.splash_potion.throw"),
            ("lingering_potion", LINGERING_POTION_TYPE, 0.05, "minecraft:entity.lingering_potion.throw"),
            ("wind_charge", WIND_CHARGE_TYPE, 0.0, "minecraft:entity.wind_charge.throw"),
        )
        for name, etype, grav, sound in specs:
            try:
                item_id = gdata.item_id(name)
            except ValueError:
                continue
            self._item_kinds[item_id] = (name, etype, grav, sound)
            self._by_name[name] = self._item_kinds[item_id]
        try:
            self._ender_eye_id = gdata.item_id("ender_eye")
        except ValueError:
            self._ender_eye_id = -1

        context.provide("throwables", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.vitals._context.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.on(InventoryPacketEvent, self.on_packet, priority=-20)
        context.on(PlayerViewEvent, self._on_view)
        context.on(PlayerLeaveEvent, self._on_player_gone)
        context.on(PlayerWorldResetEvent, self._on_player_gone)

    def _clear(self) -> None:
        self._active = False
        for proj in self._projectiles.values():
            self._release(proj)
        self._projectiles.clear()
        self._pearl_cooldowns.clear()
        self._wind_cooldowns.clear()
        self._context = None

    def _remove_instance(self, instance) -> None:
        for eid, proj in tuple(self._projectiles.items()):
            if proj.instance is instance:
                self._release(proj)
                self._projectiles.pop(eid, None)

    def _on_player_gone(self, event) -> None:
        player = event.player
        self._pearl_cooldowns.pop(player, None)
        self._wind_cooldowns.pop(player, None)
        for proj in self._projectiles.values():
            proj.viewers.discard(player)
            if proj.thrower is player:
                proj.thrower = None

    async def _send_to(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            async with asyncio.timeout(self.write_timeout):
                await player.connection.send(packet)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    async def _broadcast_sound(self, instance, pos: tuple[float, float, float], sound: str) -> None:
        if not instance.players:
            return
        pkt = NamedSound(sound, 7, pos, 0.5, 0.4 / (self.rng.random() * 0.4 + 0.8), 0)
        cx, cz = int(pos[0] // 16), int(pos[2] // 16)
        for player in tuple(instance.players):
            if player.instance is instance and player.connection.play_joined and not player.connection.closing:
                if player.has_chunk(cx, cz):
                    await self._send_to(player, pkt)

    async def throw(self, player, kind_name: str, *, potion_payload: bytes | None = None) -> _Projectile | None:
        """Spawn a throwable projectile from a player's eye position."""
        if not self._active or self._context is None or player.instance is None:
            return None
        if len(self._projectiles) >= self.max_projectiles:
            return None
        yaw, pitch = player.rotation
        shot = self._prepare_throw(player, kind_name, yaw, pitch, potion_payload)
        if shot is not None:
            await self._launch(shot, yaw, pitch)
        return shot

    def _prepare_throw(self, player, kind, yaw, pitch, payload):
        if not math.isfinite(yaw) or not -90. <= pitch <= 90.:
            return None
        motion = getattr(self._context.server, "_player_motion", None)
        state = motion._states.get(player) if motion else None
        inv = self.inventory.inventories.get(player)
        pose = state.pose if state else "crouching" if inv and inv.sneaking and not inv.flying else "standing"
        height = .4 if pose == "swimming" else 1.27 if pose == "crouching" else 1.62
        x, y, z = player.position
        yr, pr = math.radians(yaw), math.radians(pitch)
        speed = .7 if kind == "experience_bottle" else .5 if kind in ("splash_potion", "lingering_potion") else 1.5
        horizontal = math.cos(pr) * speed
        velocity = -math.sin(yr) * horizontal, -math.sin(pr) * speed, math.cos(yr) * horizontal
        return self._prepare(player.instance, kind, (x, y + height - .1, z), velocity,
                             player, player.entity_id, payload)

    async def spawn_from(
        self,
        inst,
        kind_name: str,
        origin: tuple[float, float, float],
        velocity: tuple[float, float, float],
        *,
        thrower=None,
        thrower_id: int = 0,
        yaw: float = 0.0,
        pitch: float = 0.0,
        potion_payload: bytes | None = None,
        sound: str | None = None,
    ) -> _Projectile | None:
        """Spawn a throwable projectile from an arbitrary world origin (used by players and dispensers)."""
        if not math.isfinite(yaw) or not math.isfinite(pitch):
            raise ValueError("finite projectile rotation required")
        shot = self._prepare(inst, kind_name, origin, velocity, thrower, thrower_id, potion_payload)
        if shot is not None:
            await self._launch(shot, yaw, pitch, sound)
        return shot

    def _prepare(self, inst, kind_name, origin, velocity, thrower, thrower_id, potion_payload):
        if (not self._active or self._context is None or self._context.server.instances.get(inst.name) is not inst
                or len(self._projectiles) >= self.max_projectiles):
            return None
        meta = self._by_name.get(kind_name)
        if meta is None:
            raise ValueError(f"unknown throwable kind: {kind_name}")
        kind, etype, grav, _ = meta
        sx, sy, sz = origin
        vx, vy, vz = velocity
        if (not all(math.isfinite(n) and abs(n) < 30_000_000 for n in origin)
                or not math.hypot(vx, vy, vz) <= 32.
                or type(thrower_id) is not int or not 0 <= thrower_id <= 0x7fffffff):
            raise ValueError("invalid projectile origin, speed or owner ID")
        if thrower is not None:
            if thrower.instance is not inst or thrower_id not in (0, thrower.entity_id):
                raise ValueError("thrower must belong to the source world and match its ID")
            thrower_id = thrower.entity_id
        if potion_payload is not None:
            from ..potions import canonical_potion_payload
            potion_payload = canonical_potion_payload(potion_payload)
            effects = potion_effects(potion_payload)
            if len(effects) > 40 or any(row[2] < -1 for row in effects):
                return None
        eid = self._context.server.next_entity_id()
        proj = _Projectile(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            kind=kind,
            entity_type=etype,
            instance=inst,
            thrower=thrower,
            thrower_id=thrower_id,
            x=sx,
            y=sy,
            z=sz,
            vx=vx,
            vy=vy,
            vz=vz,
            gravity=grav,
            potion_payload=potion_payload,
        )
        self._projectiles[eid] = proj
        return proj

    async def _launch(self, proj, yaw, pitch, sound=None):
        try:
            await self._show_projectile(proj, yaw, pitch)
            if self._projectiles.get(proj.entity_id) is proj:
                await self._broadcast_sound(proj.instance, (proj.x, proj.y, proj.z), sound or self._by_name[proj.kind][3])
        finally:
            self._ensure_worker()

    async def _show_projectile(self, proj, yaw, pitch):
        for viewer in tuple(proj.instance.players):
            await sync_projectile(self, self._projectiles, proj, viewer, yaw=yaw, pitch=pitch)

    async def _on_view(self, event):
        if not self._projectiles:
            return
        player = event.player
        for proj in tuple(self._projectiles.values()):
            if proj.instance is player.instance and not isinstance(proj, _Eye):
                await sync_projectile(self, self._projectiles, proj, player)

    async def _through_gateway(self, proj, pos):
        inst, owner = proj.instance, proj.thrower
        gateways = inst.server.service("end_gateways")

        def current():
            return (self._active and self._projectiles.get(proj.entity_id) is proj
                    and proj.thrower is owner and (owner is None or
                    (owner.instance is inst and owner.can_interact and self.vitals.can_act(owner))))

        if gateways is None:
            return False
        point = await gateways.destination(inst, pos, current)
        if point is None:
            return False
        # Move the pearl itself. Its normal impact after gravity resumes moves the owner.
        proj.x, proj.y, proj.z = point
        proj.vx = proj.vy = proj.vz = 0.
        remove = RemoveEntities((proj.entity_id,))
        for viewer in tuple(proj.viewers):
            await self._send_to(viewer, remove)
        proj.viewers.clear()
        if current():
            await self._show_projectile(proj, 0., 0.)
        return True

    async def on_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        packet = event.packet
        if not isinstance(packet, UseItem) or packet.hand not in (0, 1):
            return
        player, inv = event.player, event.inventory
        if self.inventory.inventories.get(player) is not inv or not player.can_interact or player.game_mode == 3:
            return
        slot = 45 if packet.hand else 36 + inv.selected
        item = inv.slots[slot]
        if item is None:
            return
        if item.item_id == self._ender_eye_id and self._ender_eye_id >= 0:
            event.handled = True
            if packet.sequence < 0:
                return
            try:
                await self._launch_eye(player, inv, packet, slot, item)
            finally:
                await self._send_to(player, BlockAck(packet.sequence))
            return

        if item.item_id not in self._item_kinds:
            return
        event.handled = True
        try:
            if packet.sequence < 0 or not self.vitals.can_act(player):
                return
            kind = self._item_kinds[item.item_id][0]
            now = self.clock()
            cooldowns = self._pearl_cooldowns if kind == "ender_pearl" else self._wind_cooldowns if kind == "wind_charge" else None
            if cooldowns is not None and now < cooldowns.get(player, 0.):
                await self.inventory.sync_player_slot(player, slot)
                return
            payload = item._component(POTION_CONTENTS) if kind in ("splash_potion", "lingering_potion") else None
            # No await between capacity check, flight registration and inventory commit.
            proj = self._prepare_throw(player, kind, packet.yaw, packet.pitch, payload)
            if proj is None:
                await self.inventory.sync_player_slot(player, slot)
                return
            if cooldowns is not None:
                ticks = 20 if kind == "ender_pearl" else 10
                cooldowns[player] = now + ticks / 20
            consume = player.game_mode in (0, 2)
            if consume:
                inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                inv.bump()
            award_stat(player, "used", item.item_id)
            await self._launch(proj, packet.yaw, packet.pitch)
            if cooldowns is not None and player in cooldowns:
                await self._send_to(player, SetCooldown("minecraft:" + kind, ticks))
            if consume and self.inventory.inventories.get(player) is inv:
                await self.inventory.refresh_inventory(player)
        finally:
            await self._send_to(player, BlockAck(packet.sequence))

    def _eye_origin(self, player, inv, packet):
        """Skip in-air use when the player is aiming at a portal frame."""
        from .block_rules import _Context, PlanRejected
        from ..world.experience import f32
        from ..world.item_outline import boxes
        from ..world.native_math import trig_lookup

        if not math.isfinite(packet.yaw) or not -90 <= packet.pitch <= 90:
            return None
        x, y, z = player.position
        world = player.instance
        motion = getattr(world.server, "_player_motion", None)
        state = motion._states.get(player) if motion is not None else None
        pose = state.pose if state is not None else "crouching" if inv.sneaking and not inv.flying else "standing"
        height, sight = (.6, .4) if pose == "swimming" else (1.5, 1.27) if pose == "crouching" else (1.8, 1.62)
        yaw = f32(packet.yaw * f32(.017453292))
        pitch = f32(packet.pitch * f32(.017453292))
        horizontal = trig_lookup(pitch, True)
        direction = (f32(-trig_lookup(yaw) * horizontal), -trig_lookup(pitch), f32(trig_lookup(yaw, True) * horizontal))
        ctx = _Context(world)
        try:
            hit = self._eye_ray._ray(ctx, (x, y + f32(sight), z), direction,
                                  5. if player.game_mode == 1 else 4.5, False, player.has_chunk, outline=boxes)
            if hit is not None and self._interactions.block(ctx.read(hit[1])).name == "end_portal_frame":
                return None
        except PlanRejected:
            return None
        return x, y + f32(height) * .5, z

    async def _launch_eye(self, player, inv, packet, slot, item):
        from ..world.landscape import LandscapeGenerator
        from ..world.structures import nearest_structure

        world = player.instance
        if (len(self._projectiles) >= self.max_projectiles or not self.vitals.can_act(player)
                or not self.inventory._active_in(player, world)
                or not isinstance(world.generator, LandscapeGenerator)):
            return
        x, y, z = player.position
        found = nearest_structure(world.generator, math.floor(x), math.floor(z), kind="stronghold")
        if found is None or not world.encoder.min_y <= found[2] < world.encoder.min_y + world.encoder.height:
            return
        origin = self._eye_origin(player, inv, packet)
        if origin is None:
            return
        target = signal_target(*origin, found[1:])
        stack = item.with_count(1)
        drop = None
        items = getattr(self.inventory, "_item_service", None)
        if items is not None and items._active:
            # Reserve before the survival roll so a full store never biases the result.
            velocity = (self.rng.random() * .2 - .1, .2, self.rng.random() * .2 - .1)
            try:
                drop = items.reserve(world, ((stack, origin, velocity),), pickup_delay=0., allow_outside_height=True)
            except (MemoryError, ValueError):
                return
        survives = self.rng.randrange(5) > 0
        if not survives and drop is not None:
            drop.abort()
            drop = None
        eid = self._context.server.next_entity_id()
        eye = _Eye(entity_id=eid, uuid=uuid_lib.uuid4(), kind="eye_of_ender", entity_type=EYE_OF_ENDER_TYPE,
                   instance=world, thrower=None, thrower_id=0, x=origin[0], y=origin[1], z=origin[2],
                   vx=0., vy=0., vz=0., gravity=0., target=target, stack=stack, survives=survives, drop=drop)
        self._projectiles[eid] = eye
        if player.game_mode != 1:
            inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
            inv.bump()
        try:
            award_stat(player, "used", item.item_id)
            if player.game_mode != 1:
                await self.inventory.refresh_inventory(player)
            await self._sync_eye(eye)
            await self._eye_sound(eye, (x, y, z), "launch", .33 + .17 * self.rng.random())
        finally:
            eye.ready = True
            self._ensure_worker()

    async def _eye_sound(self, eye, position, cue, pitch):
        packet = NamedSound("minecraft:entity.ender_eye." + cue, 6, position, 1., pitch, random.getrandbits(64) - (1 << 63))
        for player in tuple(eye.instance.players):
            if player.instance is eye.instance and math.dist(player.position, position) < 16.:
                await self._send_to(player, packet)

    @staticmethod
    def _sees_eye(player, eye):
        if (player.instance is not eye.instance or player.connection.closing or not player.connection.play_joined
                or not player.has_chunk(math.floor(eye.x) // 16, math.floor(eye.z) // 16)):
            return False
        x, _, z = player.position
        return (eye.x - x) ** 2 + (eye.z - z) ** 2 <= 64 ** 2

    async def _sync_eye(self, eye):
        eid = eye.entity_id
        update = eye.age == 1 or eye.age % 4 == 0
        spawn = sync = remove = None

        # Resolve visibility again in actual write order. A view reset may run
        # while this player waits on the connection's write lock.
        def packets():
            nonlocal spawn, sync, remove
            if not self._active or self._projectiles.get(eid) is not eye:
                return ()
            if not self._sees_eye(player, eye):
                if player not in eye.viewers:
                    return ()
                eye.viewers.discard(player)
                if player.instance is not eye.instance:
                    return ()
                if remove is None:
                    remove = (RemoveEntities((eid,)),)
                return remove
            if player not in eye.viewers:
                if spawn is None:
                    spawn = (SpawnEntity(eid, eye.uuid, eye.entity_type, eye.x, eye.y, eye.z, 0, 0,
                                         velocity=(eye.vx, eye.vy, eye.vz)),)
                    if eye.stack.components:
                        spawn += (EntityMetadata(eid, ((8, 7, eye.stack),)),)
                eye.viewers.add(player)
                return spawn
            if update:
                if sync is None:
                    sync = (EntityPositionSync(eid, eye.x, eye.y, eye.z, 0., 0., False, eye.vx, eye.vy, eye.vz),)
                return sync
            return ()

        for player in tuple(eye.instance.players):
            seen = player in eye.viewers
            if (not seen or not update) and seen == self._sees_eye(player, eye):
                continue
            try:
                async with asyncio.timeout(self.write_timeout):
                    await player.connection._send_current_packets(packets)
            except (ConnectionError, OSError, asyncio.TimeoutError):
                eye.viewers.discard(player)
                await player.connection.close()

    async def _step_eye(self, eye):
        if not eye.ready:
            return
        eye.age += 1
        fly(eye)
        inside = max(abs(eye.x), abs(eye.y), abs(eye.z)) < 30_000_000
        if inside and eye.age <= 80:
            await self._sync_eye(eye)
            return
        self._projectiles.pop(eye.entity_id, None)
        drop = eye.drop
        if drop is not None:
            if inside and drop.valid():
                # The flight has ended. Index the reserved drop only at its final position.
                with drop:
                    entity, = drop.prepare().entities
                    entity.x, entity.y, entity.z = eye.x, eye.y, eye.z
                    drop.commit()
            else:
                drop.abort()
        position = eye.x, eye.y, eye.z
        if inside:
            await self._eye_sound(eye, position, "death", 1.)
        remove = RemoveEntities((eye.entity_id,))
        for viewer in tuple(eye.viewers):
            if viewer.instance is eye.instance:
                await self._send_to(viewer, remove)
        eye.viewers.clear()
        if drop is not None and drop.committed:
            await drop.publish()
        elif inside and not eye.survives:
            event = LevelEvent(2003, tuple(map(math.floor, position)), 0)
            for viewer in tuple(eye.instance.players):
                if self._sees_eye(viewer, eye):
                    await self._send_to(viewer, event)

    @staticmethod
    def _release(projectile):
        projectile.viewers.clear()
        projectile.thrower = None
        if isinstance(projectile, _Eye) and projectile.drop is not None:
            projectile.drop.abort()

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._projectiles and self._worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="throwables-flight")
        self._worker.add_done_callback(self._finished)

    def _finished(self, task) -> None:
        if self._worker is task:
            self._worker = None

    async def _run(self) -> None:
        try:
            while self._active and self._projectiles:
                start = self.clock()
                await self.step()
                if self._active and self._projectiles:
                    await asyncio.sleep(max(0.0, 0.05 - (self.clock() - start)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    def _find_hit(self, proj: _Projectile, nx: float, ny: float, nz: float, *, gateways_enabled=True):
        world = proj.instance
        start = proj.x, proj.y, proj.z
        end = nx, ny, nz
        velocity = nx-proj.x, ny-proj.y, nz-proj.z
        block = BlockRay.projectile_block(world, start, velocity)
        distance = block[0] if block else 1.
        target, kind = None, None
        if self.entities is not None and self.entities._active:
            skip = proj.thrower_id if proj.age < 5 else 0
            for ent in self.entities._projectile_candidates(world, start, end, skip, thrown=True):
                r = ent.width * .5 + .15
                hit = BlockRay._ray_box(start, velocity, ent.position, (-r, 0., -r, r, ent.height, r), distance)
                if hit is not None and (target is None or (hit[0], ent.entity_id) < (distance, target.entity_id)):
                    distance, target, kind = hit[0], ent, "entity"
        for player in world.players:
            if (player.instance is not world or player.game_mode == 3 or not self.vitals.can_act(player)
                    or (player.entity_id == proj.thrower_id and proj.age < 5)):
                continue
            hit = BlockRay._ray_box(start, velocity, player.position, (-.45, 0., -.45, .45, 1.8, .45), distance)
            if hit is not None and (target is None or (hit[0], player.entity_id) < (distance, target.entity_id)):
                distance, target, kind = hit[0], player, "player"
        if block and block[0] <= distance:
            distance, target, kind = block[0], block[1], "block"
        if gateways_enabled and proj.kind == "ender_pearl" and (gateways := world.server.service("end_gateways")) is not None:
            contact = gateways.pearl_contact(world, start, velocity, distance)
            if contact is not None and (target is None or contact[0] < distance):
                distance, target, kind = contact[0], contact[1], "gateway"
        if target is None:
            return None
        point = tuple(a + v * distance for a, v in zip(start, velocity))
        return kind, target, point, block[2] if kind == "block" else None

    @staticmethod
    def _landing(world, point, face, width, height):
        """Keep a complete body on the incident side of the hit surface."""
        from ..world.end_gateway import bounds, inside
        from ..world.item_physics import ItemPhysics
        from .block_rules import FACES
        radius = width / 2
        limits = bounds(world)
        cache = {}
        solver = ItemPhysics(width, height)
        x, y, z = point
        for attempt in range(2):
            if attempt:
                if face is None or face == 1:
                    return None
                dx, dy, dz = FACES[face]
                x, y, z = x + dx*radius, y + dy*height, z + dz*radius
            if (world.encoder.min_y <= y <= world.encoder.min_y + world.encoder.height - height
                    and inside(limits, x, z, radius)
                    and solver.clear(world, (x-radius, y, z-radius, x+radius, y+height, z+radius), cache)):
                return x, y, z
        return None

    async def _on_impact(self, proj: _Projectile, hit_kind: str, target, hit_pos: tuple[float, float, float], face=None) -> None:
        self._projectiles.pop(proj.entity_id, None)
        cloud = None
        # Transfer the same capacity slot before yielding to any client.
        if proj.kind == "lingering_potion" and proj.potion_payload is not None:
            entries, color = cloud_contents(proj.potion_payload)
            if entries:
                timed = tuple((eid, amp, duration if duration <= 0 else max(1, duration // 4), flags)
                              for eid, amp, duration, flags in entries if eid not in (5, 6))
                instant = tuple(row for row in entries if row[0] in (5, 6))
                cloud = _Cloud(proj.instance.server.next_entity_id(), proj.instance, proj.thrower,
                               *hit_pos, timed, instant, color)
                self._projectiles[cloud.entity_id] = cloud
        if proj.viewers:
            rm = RemoveEntities((proj.entity_id,))
            for viewer in tuple(proj.viewers):
                if viewer.instance is proj.instance:
                    await self._send_to(viewer, rm)
            proj.viewers.clear()

        inst = proj.instance
        if self._context is None or self._context.server.instances.get(inst.name) is not inst:
            return
        if hit_kind == "block" and target is not None:
            mech = getattr(self._context.server, "_mechanisms", None)
            if mech is not None and mech._active:
                bstate = inst.get_block(*target)
                if self._interactions.block(bstate).name == "target":
                    await mech.hit_target(inst, target, hit_pos, is_arrow=False)
        if not self._active or self._context.server.instances.get(inst.name) is not inst:
            return
        if hit_kind in ("player", "entity") and target.instance is not inst:
            target = None
        if proj.thrower is not None and not self.vitals._valid_attacker(proj.thrower, inst):
            proj.thrower = None
        hx, hy, hz = hit_pos
        motion = self.entities._motion if self.entities is not None else None
        pmotion = getattr(self._context.server, "_player_motion", None)

        if proj.kind == "snowball":
            if hit_kind == "entity" and target is not None and self.entities is not None and self.entities.contains(target):
                if motion is not None and motion.tracked(target):
                    motion.knockback(target, (proj.vx, proj.vz), strength=0.4)
                dmg = 3.0 if target.kind.name == "blaze" else 0.0
                if dmg > 0.0:
                    await self.entities.damage(target, dmg, attacker=proj.thrower, damage_type="minecraft:thrown", position=hit_pos)
            elif hit_kind == "player" and target is not None and pmotion is not None:
                imp = pmotion.prepare_impulse(target, (((-proj.vx, -proj.vz), 0.4),))
                if imp is not None and imp.commit():
                    await imp.publish()

        elif proj.kind == "egg":
            if hit_kind == "entity" and target is not None and motion is not None and motion.tracked(target):
                motion.knockback(target, (proj.vx, proj.vz), strength=0.35)
            if self.entities is not None and self.entities._active and self.rng.randrange(8) == 0:
                count = 4 if self.rng.randrange(32) == 0 else 1
                if len(self.entities._entities) + count > self.entities.max_entities:
                    return
                from .entities import baby_entity_types
                baby = baby_entity_types()["chicken"][0]
                point = self._landing(inst, hit_pos, face, baby.width, baby.height)
                if point is None:
                    return
                spawned = False
                for _ in range(count):
                    try:
                        chick = self.entities.create(inst, "chicken", point, baby=True)
                    except (MemoryError, ValueError):
                        break
                    if self.activators is not None:
                        self.activators.activate(chick)
                    spawned = True
                if spawned:
                    await self.entities.refresh(instance=inst)

        elif proj.kind == "ender_pearl":
            thrower = proj.thrower
            if (
                thrower is not None
                and thrower.instance is inst
                and getattr(thrower, "connection", None) is not None
                and not thrower.connection.closing and thrower.can_interact
                and self.vitals.can_act(thrower)
            ):
                point = self._landing(inst, hit_pos, face, self.vitals._data["player_width"],
                                      self.vitals._data["player_height"])
                if point is None:
                    return
                await thrower.teleport(*point, *thrower.rotation)
                if pmotion is not None:
                    pmotion.reset_fall_distance(thrower)
                await self._broadcast_sound(inst, point, "minecraft:entity.player.teleport")
                if thrower.instance is inst and thrower.game_mode in (0, 2):
                    await self.vitals.damage(thrower, 5.0, damage_type="minecraft:ender_pearl")

        elif proj.kind == "experience_bottle":
            await self._broadcast_sound(inst, hit_pos, "minecraft:entity.splash_potion.break")
            if self.experience is not None and self.experience._active:
                xp = self.rng.randint(3, 11)
                try:
                    await self.experience.award(inst, xp, hit_pos)
                except MemoryError:
                    # A full optional XP store must not stop other flights.
                    return

        elif proj.kind in ("splash_potion", "lingering_potion"):
            await self._broadcast_sound(inst, hit_pos, "minecraft:entity.splash_potion.break")
            if cloud is not None:
                await self._show_projectile(cloud, 0., 0.)
                return
            payload = proj.potion_payload
            if payload is not None and matches_potion(payload, "water"):
                # Extinguish nearby fire/soul_fire and harm fire-sensitive mobs
                bx, by, bz = math.floor(hx), math.floor(hy), math.floor(hz)
                e = inst.encoder
                changes, previous = {}, {}
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            cx, cy, cz = bx + dx, by + dy, bz + dz
                            if abs(cx) < 30_000_000 and abs(cz) < 30_000_000 and e.min_y <= cy < e.min_y + e.height:
                                st = inst.get_block(cx, cy, cz)
                                if st != 0 and self._interactions.block(st).name in ("fire", "soul_fire"):
                                    changes[(cx, cy, cz)] = 0
                                    previous[(cx, cy, cz)] = st
                if changes:
                    try:
                        committed = inst.set_blocks(((*p, 0, False) for p in changes), expected=previous)
                    except MemoryError:
                        committed = False
                    if committed:
                        await publish_changes(inst, changes, previous)
                fire = getattr(self.vitals, "_fire_service", None)
                if fire is not None and fire._active:
                    for pl in tuple(inst.players):
                        if pl.instance is inst and math.dist(pl.position, hit_pos) <= 4. and fire.is_burning(pl):
                            await fire.extinguish(pl)
                if self.entities is not None and self.entities._active:
                    for ent in tuple(self.entities._nearby_species(inst, hit_pos, 4.)):
                        if ent.instance is not inst or ent.dead:
                            continue
                        if fire is not None and fire._active and fire.is_burning(ent):
                            await fire.extinguish(ent)
                        if ent.instance is inst and ent.kind.name in ("blaze", "enderman"):
                            await self.entities.damage(ent, 1., attacker=proj.thrower,
                                                       damage_type="minecraft:indirect_magic", position=hit_pos)
            elif payload is not None:
                entries = potion_effects(payload)
                if entries:
                    await self._splash(proj, hit_pos, entries)

        elif proj.kind == "wind_charge":
            await self._broadcast_sound(inst, hit_pos, "minecraft:entity.wind_charge.wind_burst")
            if self.entities is not None and self.entities._active and motion is not None:
                for ent in self.entities._nearby_species(inst, hit_pos, 3.5):
                    if motion.tracked(ent):
                        push = self._wind_push(inst, hit_pos, ent.position, ent.height * .5, .8)
                        if push is not None:
                            motion.push(ent, push)
            if pmotion is not None:
                for pl in tuple(inst.players):
                    if pl.instance is not inst or pl.game_mode == 3 or not self.vitals.can_act(pl):
                        continue
                    if math.dist(pl.position, hit_pos) > 3.5:
                        continue
                    push = self._wind_push(inst, hit_pos, pl.position, .9, .75 * (1. - pmotion.resistance(pl)))
                    if push is None:
                        continue
                    value = tuple(max(-4., min(4., v + dv)) for v, dv in zip(pmotion.velocity(pl), push))
                    if await pmotion.set_velocity(pl, value) and pl.instance is inst and push[1] > 0:
                        pmotion.reset_fall_distance(pl)

    @staticmethod
    def _wind_push(world, center, feet, height, strength):
        from ..world.blast import impact
        if strength <= 0.:
            return None
        result = impact(center, 1.75, feet, height, 1.)
        if result is None or not any(result[1]):
            return None
        # A single visibility ray keeps the cost bounded for a crowd around a charge.
        direction = feet[0]-center[0], feet[1]+height-center[1], feet[2]-center[2]
        obstruction = BlockRay.projectile_block(world, center, direction)
        if obstruction is not None and obstruction[0] < 1. - 1e-7:
            return None
        return tuple(component * strength for component in result[1])

    async def _splash(self, proj, hit, entries):
        world = proj.instance
        # ProjectileUtil.computeMargin grows from the third flight tick.
        margin = min(.3, max(0, proj.age - 2) / 20)
        instant = tuple(row for row in entries if row[0] in (5, 6))
        policy = getattr(self.vitals, "_effect_service", None)
        if world.players and (instant or (policy and policy._active)):
            timed = tuple(row for row in entries if row[0] not in (5, 6))
            data = self.vitals._data
            for player in tuple(world.players):
                if player.instance is not world or player.game_mode == 3 or not self.vitals.can_act(player):
                    continue
                scale = _splash_scale(hit, player.position, data["player_width"], data["player_height"], margin)
                if scale:
                    additions = tuple(_scaled_effects(timed, scale)) if timed else ()
                    await self._apply_potion(proj, player, True, additions, instant, scale, hit)
        if instant and self.entities is not None and self.entities._active:
            x, y, z = hit
            # Snapshot local bodies once, even for mixtures with several instant effects.
            nearby = self.entities._projectile_candidates(
                world, (x-4.125, y-2., z-4.125), (x+4.125, y+2.25, z+4.125), 0, thrown=True)
            for actor in tuple(nearby):
                if actor.instance is not world or actor.dead:
                    continue
                scale = _splash_scale(hit, actor.position, actor.width, actor.height, margin)
                if scale:
                    await self._apply_potion(proj, actor, False, (), instant, scale, hit)

    async def _apply_potion(self, shot, actor, player, timed, instant, scale, hit=None):
        world = shot.instance
        provider = self.vitals if player else self.entities
        applied = False
        policy = getattr(self.vitals, "_effect_service", None) if player else None
        if timed and policy is not None and policy._active:
            try:
                batch = await policy.prepare(actor, timed)
            except MemoryError:
                batch = None
            if batch is not None:
                try:
                    if actor.instance is world and self._active and batch.valid():
                        batch.commit()
                        await batch.publish()
                        applied = batch.changed
                finally:
                    batch.abort()
        for effect, amp, _, flags in instant:
            if actor.instance is not world or not self._active:
                break
            heal = (effect == 5) != (not player and actor.kind.name in INVERTED_HEALING)
            amount = int(((4 if heal else 6) << min(amp, 10)) * scale + .5)
            if not amount:
                continue
            if player and policy is not None and policy._active and policy.server.events.has(EffectApplyEvent):
                event = await policy.server.events.emit(EffectApplyEvent(actor, policy.names[effect], amp, 1, flags))
                if event.cancelled or not policy._live(actor) or actor.instance is not world or not self._active:
                    continue
            if heal:
                await provider.heal(actor, float(amount))
            else:
                source = shot.thrower
                if source is not None and not self.vitals._valid_attacker(source, world):
                    shot.thrower = source = None
                await provider.damage(actor, float(amount), attacker=source,
                                      damage_type="minecraft:indirect_magic", position=hit)
            applied = True
        return applied

    async def _apply_cloud(self, cloud, actor, player):
        applied = await self._apply_potion(cloud, actor, player, cloud.timed, cloud.instant, .5)
        if applied:
            cloud.retry[actor.entity_id] = cloud.age + 20
            cloud.radius -= .5

    async def _step_cloud(self, cloud):
        from ..world.experience import f32
        cloud.age += 1
        if cloud.age < 10:
            return
        cloud.radius = f32(cloud.radius - f32(.005))
        if cloud.radius >= .5 and cloud.age % 5 == 0:
            for identity, deadline in tuple(cloud.retry.items()):
                if deadline <= cloud.age:
                    del cloud.retry[identity]
            world = cloud.instance
            policy = getattr(self.vitals, "_effect_service", None)
            targets = tuple(world.players) if cloud.instant or (policy and policy._active) else ()
            for player in targets:
                if cloud.radius < .5 or not self._active:
                    break
                if (player.game_mode != 3 and self.vitals.can_act(player)
                        and cloud.touches(player, self.vitals._data["player_height"])):
                    await self._apply_cloud(cloud, player, True)
            if cloud.instant and cloud.radius >= .5 and self.entities is not None and self.entities._active:
                # Only snapshot local candidates. Tall actors may overlap from below.
                x, z, r = cloud.x, cloud.z, cloud.radius
                for cx in range(math.floor(x-r)//16, math.floor(x+r)//16+1):
                    for cz in range(math.floor(z-r)//16, math.floor(z+r)//16+1):
                        for identity in tuple(self.entities._cells.get((world, cx, cz), ())):
                            if cloud.radius < .5 or not self._active:
                                break
                            actor = self.entities.get(identity)
                            if actor is not None and not actor.dead and cloud.touches(actor, actor.height):
                                await self._apply_cloud(cloud, actor, False)
        if self._projectiles.get(cloud.entity_id) is not cloud:
            return
        if cloud.radius < .5 or cloud.age >= 610:
            self._projectiles.pop(cloud.entity_id)
            packet = RemoveEntities((cloud.entity_id,))
            for viewer in tuple(cloud.viewers):
                if viewer.instance is cloud.instance:
                    await self._send_to(viewer, packet)
            self._release(cloud)
        elif cloud.viewers and cloud.age % 5 == 0:
            entries = ((8, 3, cloud.radius),)
            if cloud.age == 10:
                entries += ((9, 8, False),)
            update = EntityMetadata(cloud.entity_id, entries)
            for viewer in tuple(cloud.viewers):
                await sync_projectile(self, self._projectiles, cloud, viewer, update)

    async def step(self) -> int:
        if not self._active or not self._projectiles:
            return 0
        count = 0
        for eid, proj in tuple(self._projectiles.items()):
            if self._projectiles.get(eid) is not proj:
                continue
            inst = proj.instance
            if self._context is None or self._context.server.instances.get(inst.name) is not inst:
                self._release(proj)
                self._projectiles.pop(eid, None)
                continue
            count += 1
            if isinstance(proj, _Cloud):
                await self._step_cloud(proj)
                continue
            if isinstance(proj, _Eye):
                await self._step_eye(proj)
                continue
            proj.age += 1
            e = inst.encoder
            nx = proj.x + proj.vx
            ny = proj.y + proj.vy
            nz = proj.z + proj.vz

            if ny < e.min_y - 32 or proj.age > 1200 or abs(nx) >= 30_000_000 or abs(nz) >= 30_000_000:
                self._projectiles.pop(eid, None)
                rm = RemoveEntities((eid,))
                for viewer in tuple(proj.viewers):
                    await self._send_to(viewer, rm)
                proj.viewers.clear()
                continue

            hit = self._find_hit(proj, nx, ny, nz)
            if hit is not None and hit[0] == "gateway":
                if await self._through_gateway(proj, hit[1]) or self._projectiles.get(eid) is not proj:
                    continue
                hit = self._find_hit(proj, nx, ny, nz, gateways_enabled=False)
            if hit is not None:
                await self._on_impact(proj, *hit)
                continue

            crossed = (math.floor(proj.x)//16 != math.floor(nx)//16
                       or math.floor(proj.z)//16 != math.floor(nz)//16)
            proj.x, proj.y, proj.z = nx, ny, nz
            drag = 1.0 if proj.kind == "wind_charge" else 0.99
            proj.vx *= drag
            proj.vz *= drag
            proj.vy = max(-3.92, proj.vy * drag - proj.gravity)

            if crossed or proj.viewers:
                await publish_motion(self, self._projectiles, proj, crossed)
        return count

    async def close(self) -> None:
        self._active = False
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        for proj in tuple(self._projectiles.values()):
            rm = RemoveEntities((proj.entity_id,))
            for viewer in tuple(proj.viewers):
                await self._send_to(viewer, rm)
            proj.viewers.clear()
        for proj in self._projectiles.values():
            self._release(proj)
        self._projectiles.clear()
        self._pearl_cooldowns.clear()
        self._wind_cooldowns.clear()
