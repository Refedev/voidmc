"""Opt-in lazy throwable projectiles: thrown items and guided Ender Eyes."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time
import uuid as uuid_lib

from ..events import BlocksChangedEvent, InventoryPacketEvent, PlayerLeaveEvent, PlayerWorldResetEvent
from ..interaction_data import interaction_data
from ..potions import POTION_CONTENTS, matches_potion, potion_effects
from ..protocol.packets.effects import NamedSound, SetCooldown
from ..protocol.packets.entities import EntityMetadata, EntityPositionSync, EntityVelocity, RemoveEntities, SpawnEntity, angle_byte
from ..protocol.packets.gameplay import BlockAck, ItemStack, LevelEvent, UseItem
from ..world.block_ray import BlockRay
from ..world.ender_eye import fly, signal_target
from .block_interaction import broadcast_changes

SNOWBALL_TYPE = 120
EGG_TYPE = 39
ENDER_PEARL_TYPE = 44
EXPERIENCE_BOTTLE_TYPE = 48
SPLASH_POTION_TYPE = 105
LINGERING_POTION_TYPE = 106
WIND_CHARGE_TYPE = 143
EYE_OF_ENDER_TYPE = 50

_UNDEAD_MOBS = frozenset((
    "zombie", "skeleton", "drowned", "stray", "bogged", "wither_skeleton",
    "zombified_piglin", "phantom", "wither", "zoglin", "zombie_villager",
))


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


@dataclass(slots=True, kw_only=True)
class _Eye(_Projectile):
    target: tuple
    stack: ItemStack
    survives: bool
    drop: object
    ready: bool = False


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
        self.max_projectiles = max_projectiles
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)

        self._context = None
        self._active = False
        self._interactions = None
        self._item_kinds: dict[int, tuple[str, int, float, str]] = {}
        self._pearl_id: int = -1
        self._ender_eye_id: int = -1
        self._pearl_cooldowns: dict[object, float] = {}
        self._wind_cooldowns: dict[object, float] = {}
        self._projectiles: dict[int, _Projectile] = {}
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
        self._gateway_state = self._interactions.by_name["end_gateway"].default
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
            if name == "ender_pearl":
                self._pearl_id = item_id
        try:
            self._ender_eye_id = gdata.item_id("ender_eye")
        except ValueError:
            self._ender_eye_id = -1

        context.provide("throwables", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.on(InventoryPacketEvent, self.on_packet, priority=-20)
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
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    async def _broadcast_sound(self, instance, pos: tuple[float, float, float], sound: str) -> None:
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
        meta = next((v for v in self._item_kinds.values() if v[0] == kind_name), None)
        if meta is None:
            raise ValueError(f"unknown throwable kind: {kind_name}")
        kind, etype, grav, sound = meta
        inst = player.instance
        x, y, z = player.position
        yaw, pitch = player.rotation
        yr, pr = math.radians(yaw), math.radians(pitch)
        if kind == "experience_bottle":
            speed = 0.7
        elif kind in ("splash_potion", "lingering_potion"):
            speed = 0.5
        else:
            speed = 1.5
        vx = -math.sin(yr) * math.cos(pr) * speed
        vy = -math.sin(pr) * speed
        vz = math.cos(yr) * math.cos(pr) * speed
        sx, sy, sz = x, y + 1.52, z
        return await self.spawn_from(
            inst,
            kind,
            (sx, sy, sz),
            (vx, vy, vz),
            thrower=player,
            thrower_id=player.entity_id,
            yaw=yaw,
            pitch=pitch,
            potion_payload=potion_payload,
            sound=sound,
        )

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
        if not self._active or self._context is None or self._context.server.instances.get(inst.name) is not inst:
            return None
        if len(self._projectiles) >= self.max_projectiles:
            return None
        meta = next((v for v in self._item_kinds.values() if v[0] == kind_name), None)
        if meta is None:
            raise ValueError(f"unknown throwable kind: {kind_name}")
        kind, etype, grav, default_sound = meta
        sx, sy, sz = origin
        vx, vy, vz = velocity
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
        await self._show_projectile(proj, yaw, pitch)
        await self._broadcast_sound(inst, (sx, sy, sz), sound or default_sound)
        self._ensure_worker()
        return proj

    async def _show_projectile(self, proj, yaw, pitch):
        inst = proj.instance
        sx, sz = proj.x, proj.z
        pkt = SpawnEntity(
            proj.entity_id,
            proj.uuid,
            proj.entity_type,
            proj.x,
            proj.y,
            proj.z,
            angle_byte(yaw),
            angle_byte(pitch),
            velocity=(proj.vx, proj.vy, proj.vz),
            object_data=proj.thrower_id,
        )
        cx, cz = math.floor(sx) // 16, math.floor(sz) // 16
        for viewer in tuple(inst.players):
            if viewer.instance is inst and viewer.connection.play_joined and not viewer.connection.closing and viewer.has_chunk(cx, cz):
                if await self._send_to(viewer, pkt):
                    proj.viewers.add(viewer)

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
            kind, _, _, _ = self._item_kinds[item.item_id]
            now = self.clock()
            if kind == "ender_pearl":
                if now < self._pearl_cooldowns.get(player, 0.0):
                    return
                self._pearl_cooldowns[player] = now + 1.0
                await self._send_to(player, SetCooldown("minecraft:ender_pearl", 20))
            elif kind == "wind_charge":
                if now < self._wind_cooldowns.get(player, 0.0):
                    return
                self._wind_cooldowns[player] = now + 0.5
                await self._send_to(player, SetCooldown("minecraft:wind_charge", 10))
            payload = item._component(POTION_CONTENTS) if kind in ("splash_potion", "lingering_potion") else None
            if player.game_mode in (0, 2):
                inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                inv.bump()
                await self.inventory.refresh_inventory(player)
            await self.throw(player, kind, potion_payload=payload)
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
        from ..statistics import award_stat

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

    def _find_hit(self, proj: _Projectile, nx: float, ny: float, nz: float):
        inst = proj.instance
        e = inst.encoder
        steps = max(1, int(math.ceil(math.dist((proj.x, proj.y, proj.z), (nx, ny, nz)) * 4)))
        prev_x, prev_y, prev_z = proj.x, proj.y, proj.z
        for i in range(1, steps + 1):
            t = i / steps
            px = proj.x + (nx - proj.x) * t
            py = proj.y + (ny - proj.y) * t
            pz = proj.z + (nz - proj.z) * t
            bx, by, bz = math.floor(px), math.floor(py), math.floor(pz)
            if abs(bx) < 30_000_000 and abs(bz) < 30_000_000 and e.min_y <= by < e.min_y + e.height:
                st = inst.get_block(bx, by, bz)
                if st != 0:
                    if proj.kind == "ender_pearl" and st == self._gateway_state:
                        gateways = inst.server.service("end_gateways")
                        if gateways is not None and gateways.ready(inst, (bx, by, bz)):
                            return ("gateway", (bx, by, bz), (px, py, pz))
                    for a, b, c, d, top, f in self._interactions.boxes(st):
                        if bx + a <= px <= bx + d and by + b <= py <= by + top and bz + c <= pz <= bz + f:
                            return ("block", (bx, by, bz), (prev_x, prev_y, prev_z))
            if self.entities is not None and self.entities._active:
                for ent in tuple(self.entities.entities):
                    if ent.instance is not inst or ent.dead:
                        continue
                    r = ent.width * 0.5 + 0.15
                    ex, ey, ez = ent.position
                    if abs(px - ex) <= r and abs(pz - ez) <= r and ey <= py <= ey + ent.height:
                        return ("entity", ent, (px, py, pz))
            if proj.age >= 3:
                for pl in tuple(inst.players):
                    if pl.instance is not inst or pl.game_mode == 3 or (pl is proj.thrower and proj.age < 5):
                        continue
                    px0, py0, pz0 = pl.position
                    if abs(px - px0) <= 0.45 and abs(pz - pz0) <= 0.45 and py0 <= py <= py0 + 1.8:
                        return ("player", pl, (px, py, pz))
            prev_x, prev_y, prev_z = px, py, pz
        return None

    async def _on_impact(self, proj: _Projectile, hit_kind: str, target, hit_pos: tuple[float, float, float]) -> None:
        self._projectiles.pop(proj.entity_id, None)
        rm = RemoveEntities((proj.entity_id,))
        for viewer in tuple(proj.viewers):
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
        hx, hy, hz = hit_pos
        motion = self._context.server.service("living_physics")
        pmotion = getattr(self._context.server, "_player_motion", None)

        if proj.kind == "snowball":
            if hit_kind == "entity" and target is not None and self.entities is not None and self.entities.contains(target):
                if motion is not None and motion.tracked(target):
                    motion.knockback(target, (proj.vx, proj.vz), strength=0.4)
                dmg = 3.0 if target.kind.name == "blaze" else 0.0
                if dmg > 0.0:
                    await self.entities.damage(target, dmg, attacker=proj.thrower, damage_type="minecraft:thrown", position=hit_pos)
            elif hit_kind == "player" and target is not None and pmotion is not None:
                imp = pmotion.prepare_impulse(target, (((proj.vx, proj.vz), 0.4),))
                if imp is not None and imp.commit():
                    await imp.publish()

        elif proj.kind == "egg":
            if hit_kind == "entity" and target is not None and motion is not None and motion.tracked(target):
                motion.knockback(target, (proj.vx, proj.vz), strength=0.35)
            if self.entities is not None and self.entities._active and self.rng.randrange(8) == 0:
                count = 4 if self.rng.randrange(32) == 0 else 1
                spawned = False
                for _ in range(count):
                    try:
                        chick = self.entities.create(inst, "chicken", hit_pos, baby=True)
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
                and not thrower.connection.closing
                and self.vitals.can_act(thrower)
            ):
                e = inst.encoder
                ty = max(e.min_y + 1.0, min(e.min_y + e.height - 2.0, hy))
                await thrower.teleport(hx, ty, hz, *thrower.rotation)
                await self._broadcast_sound(inst, (hx, ty, hz), "minecraft:entity.player.teleport")
                if thrower.game_mode in (0, 2):
                    await self.vitals.damage(thrower, 5.0, damage_type="minecraft:ender_pearl")

        elif proj.kind == "experience_bottle":
            await self._broadcast_sound(inst, hit_pos, "minecraft:entity.splash_potion.break")
            if self.experience is not None and self.experience._active:
                xp = self.rng.randint(3, 11)
                await self.experience.award(inst, xp, hit_pos)

        elif proj.kind in ("splash_potion", "lingering_potion"):
            await self._broadcast_sound(inst, hit_pos, "minecraft:entity.splash_potion.break")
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
                if changes and inst.set_blocks(((*p, 0, False) for p in changes), expected=previous):
                    if self._context.server.events.has(BlocksChangedEvent):
                        await self._context.server.events.emit(
                            BlocksChangedEvent(inst, tuple((p, previous[p], 0) for p in changes))
                        )
                    await broadcast_changes(inst, changes, previous=previous)
                if self.entities is not None and self.entities._active:
                    for ent in tuple(self.entities.entities):
                        if ent.instance is inst and not ent.dead and ent.kind.name in ("blaze", "enderman"):
                            if math.dist(ent.position, hit_pos) <= 4.0:
                                await self.entities.damage(
                                    ent, 1.0, attacker=proj.thrower, damage_type="minecraft:indirect_magic", position=hit_pos
                                )
            elif payload is not None:
                entries = potion_effects(payload)
                if entries:
                    effects_svc = self._context.server.service("effects")
                    lingering_scale = 0.5 if proj.kind == "lingering_potion" else 1.0
                    if effects_svc is not None and effects_svc._active:
                        for pl in tuple(inst.players):
                            if pl.instance is not inst or pl.game_mode == 3 or not self.vitals.can_act(pl):
                                continue
                            dist = math.dist((pl.position[0], pl.position[1] + 0.9, pl.position[2]), hit_pos)
                            if dist <= 4.0:
                                scale = max(0.25, (1.0 - dist / 4.0) * lingering_scale)
                                additions = tuple(
                                    (eid, amp, 1 if eid in (5, 6) or dur <= 1 else max(1, int(dur * scale)), flags)
                                    for eid, amp, dur, flags in entries
                                )
                                batch = await effects_svc.prepare(pl, additions)
                                if batch is not None:
                                    try:
                                        if batch.valid():
                                            batch.commit()
                                            await batch.publish()
                                    finally:
                                        batch.abort()
                    if self.entities is not None and self.entities._active:
                        for eid, amp, _dur, _flags in entries:
                            if eid not in (5, 6):
                                continue
                            for ent in tuple(self.entities.entities):
                                if ent.instance is not inst or ent.dead:
                                    continue
                                if math.dist(ent.position, hit_pos) <= 4.0:
                                    undead = ent.kind.name in _UNDEAD_MOBS
                                    heal_kind = (eid == 5 and not undead) or (eid == 6 and undead)
                                    val = float(4 << min(amp, 10))
                                    if heal_kind:
                                        await self.entities.heal(ent, val)
                                    else:
                                        amt = float(6 << min(amp, 10))
                                        await self.entities.damage(
                                            ent, amt, attacker=proj.thrower, damage_type="minecraft:indirect_magic", position=hit_pos
                                        )

        elif proj.kind == "wind_charge":
            await self._broadcast_sound(inst, hit_pos, "minecraft:entity.wind_charge.wind_burst")
            if self.entities is not None and self.entities._active and motion is not None:
                for ent in tuple(self.entities.entities):
                    if ent.instance is not inst or ent.dead:
                        continue
                    dist = math.dist(ent.position, hit_pos)
                    if dist <= 3.5 and motion.tracked(ent):
                        dx = ent.position[0] - hx
                        dz = ent.position[2] - hz
                        if abs(dx) < 1e-5 and abs(dz) < 1e-5:
                            dx = 0.05
                        motion.knockback(ent, (dx, dz), strength=0.8)
            if pmotion is not None:
                for pl in tuple(inst.players):
                    if pl.instance is not inst or pl.game_mode == 3 or not self.vitals.can_act(pl):
                        continue
                    dist = math.dist((pl.position[0], pl.position[1] + 0.9, pl.position[2]), hit_pos)
                    if dist <= 3.5:
                        st = pmotion._ensure(pl)
                        if st is not None:
                            st.fall = 0.0
                        dx = pl.position[0] - hx
                        dz = pl.position[2] - hz
                        if abs(dx) < 1e-5 and abs(dz) < 1e-5:
                            dx = 0.05
                        imp = pmotion.prepare_impulse(pl, (((dx, dz), 0.75),))
                        if imp is not None and imp.commit():
                            await imp.publish()

    async def step(self) -> int:
        if not self._active or not self._projectiles:
            return 0
        count = 0
        for eid, proj in tuple(self._projectiles.items()):
            inst = proj.instance
            if self._context is None or self._context.server.instances.get(inst.name) is not inst:
                self._release(proj)
                self._projectiles.pop(eid, None)
                continue
            count += 1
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
                hit = None
            if hit is not None:
                await self._on_impact(proj, *hit)
                continue

            proj.x, proj.y, proj.z = nx, ny, nz
            drag = 1.0 if proj.kind == "wind_charge" else 0.99
            proj.vx *= drag
            proj.vz *= drag
            proj.vy = max(-3.92, proj.vy * drag - proj.gravity)

            pos_pkt = EntityPositionSync(proj.entity_id, proj.x, proj.y, proj.z, 0.0, 0.0, False, proj.vx, proj.vy, proj.vz)
            vel_pkt = EntityVelocity(proj.entity_id, (proj.vx, proj.vy, proj.vz))
            for viewer in tuple(proj.viewers):
                if viewer.instance is not inst or viewer.connection.closing:
                    proj.viewers.discard(viewer)
                    continue
                await self._send_to(viewer, pos_pkt)
                await self._send_to(viewer, vel_pkt)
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
