"""Opt-in 26.1 Boats, Bamboo Raft, Minecarts & Mounted Riding (`SetPassengers`, `vehicle_move`, `steer_boat`)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import time
import uuid as uuid_lib

from ..events import (
    InventoryPacketEvent,
    PacketReceiveEvent,
    PlayerDeathEvent,
    PlayerLeaveEvent,
    PlayerViewEvent,
    PlayerWorldChangedEvent,
    PlayerWorldResetEvent,
)
from ..interaction_data import interaction_data
from ..protocol import nbt
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import EntityMetadata, EntityPositionSync, RemoveEntities, SpawnEntity, angle_byte
from ..protocol.packets.gameplay import (
    BlockAck, CloseContainer, CloseScreen, ContainerClick, ContainerContent,
    EntityInteract, ItemStack, OpenScreen, PlayerAction, PlayerInput, UseItem, UseItemOn,
)
from ..protocol.packets.protocol_extra import ClientboundVehicleMove, ServerboundVehicleMove, SetPassengers, SteerBoat
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from .block_interaction import broadcast_block_sound
from .inventory import InventoryClicks

_BOAT_TYPES: dict[str, int] = {
    "acacia_boat": 0,
    "acacia_chest_boat": 1,
    "bamboo_raft": 9,
    "bamboo_chest_raft": 8,
    "birch_boat": 12,
    "birch_chest_boat": 13,
    "chest_minecart": 25,
    "cherry_boat": 23,
    "cherry_chest_boat": 24,
    "dark_oak_boat": 33,
    "dark_oak_chest_boat": 34,
    "furnace_minecart": 56,
    "hopper_minecart": 65,
    "jungle_boat": 74,
    "jungle_chest_boat": 75,
    "mangrove_boat": 81,
    "mangrove_chest_boat": 82,
    "minecart": 85,
    "oak_boat": 89,
    "oak_chest_boat": 90,
    "pale_oak_boat": 94,
    "pale_oak_chest_boat": 95,
    "spruce_boat": 125,
    "spruce_chest_boat": 126,
    "tnt_minecart": 133,
}
MINECART_TYPE = 85
_RIDEABLE_VEHICLES = frozenset((
    "acacia_boat", "bamboo_raft", "birch_boat", "cherry_boat", "dark_oak_boat",
    "jungle_boat", "mangrove_boat", "oak_boat", "pale_oak_boat", "spruce_boat",
    "acacia_chest_boat", "bamboo_chest_raft", "birch_chest_boat", "cherry_chest_boat",
    "dark_oak_chest_boat", "jungle_chest_boat", "mangrove_chest_boat",
    "oak_chest_boat", "pale_oak_chest_boat", "spruce_chest_boat", "minecart",
))
_CHEST_VEHICLES = frozenset((
    "acacia_chest_boat", "bamboo_chest_raft", "birch_chest_boat", "cherry_chest_boat",
    "dark_oak_chest_boat", "jungle_chest_boat", "mangrove_chest_boat",
    "oak_chest_boat", "pale_oak_chest_boat", "spruce_chest_boat", "chest_minecart",
))

_RAIL_NAMES = frozenset(("rail", "powered_rail", "detector_rail", "activator_rail"))
_RAIL_VECTORS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "north_south": ((0, 0, -1), (0, 0, 1)),
    "east_west": ((-1, 0, 0), (1, 0, 0)),
    "ascending_east": ((-1, 0, 0), (1, 1, 0)),
    "ascending_west": ((1, 0, 0), (-1, 1, 0)),
    "ascending_north": ((0, 0, 1), (0, 1, -1)),
    "ascending_south": ((0, 0, -1), (0, 1, 1)),
    "south_east": ((0, 0, 1), (1, 0, 0)),
    "south_west": ((0, 0, 1), (-1, 0, 0)),
    "north_west": ((0, 0, -1), (-1, 0, 0)),
    "north_east": ((0, 0, -1), (1, 0, 0)),
}


@dataclass(slots=True)
class _Vehicle:
    entity_id: int
    uuid: uuid_lib.UUID
    kind: str  # item name e.g. "oak_boat", "minecart"
    entity_type: int
    instance: object
    x: float
    y: float
    z: float
    yaw: float = 0.0
    pitch: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    on_ground: bool = True
    alive: bool = True
    is_boat: bool = True
    passengers: list = field(default_factory=list)
    viewers: set = field(default_factory=set)
    paddles: tuple[bool, bool] = (False, False)
    storage: list | None = None
    container_obj: object = None
    fuel_ticks: int = 0
    tnt_fuse: int = -1
    hopper_cooldown: int = 0

    @property
    def position(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)

    @property
    def is_vehicle(self) -> bool:
        return True


@dataclass(slots=True)
class _VehicleStorageSession:
    player: object
    inventory: object
    vehicle: _Vehicle
    window: int
    menu_type: int
    state: int = 0
    drag: int = -1
    drag_slots: int = 0


class _VehicleStoragePlan(InventoryClicks):
    __slots__ = ("slots", "cursor", "state", "drag", "drag_slots", "size")

    def __init__(self, session: _VehicleStorageSession) -> None:
        self.size = len(session.vehicle.storage)
        inv = session.inventory
        self.slots = [*session.vehicle.storage, *inv.slots[9:45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag, self.drag_slots = session.drag, session.drag_slots

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF

    def slot_range(self):
        return range(len(self.slots))

    def quick_move_targets(self, slot: int):
        return range(self.size + 35, self.size - 1, -1) if slot < self.size else range(self.size)

    def hotbar_slot(self, button: int) -> int:
        return self.size + 27 + button


class VehiclesModule:
    """Zero-idle-task vehicles: Boats (all woods + bamboo raft), Minecarts on rails, and Living Mount riding."""

    def __init__(
        self,
        inventory,
        *,
        entities=None,
        items=None,
        vitals=None,
        max_vehicles: int = 128,
        auto_tick: bool = True,
        clock=time.monotonic,
        write_timeout: float = 0.25,
    ) -> None:
        if type(max_vehicles) is not int or not 1 <= max_vehicles <= 2048:
            raise ValueError("max_vehicles must be 1..2048")
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.entities = entities
        self.items = items
        self.vitals = vitals
        self.max_vehicles = max_vehicles
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.write_timeout = float(write_timeout)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None
        self._item_map: dict[int, tuple[str, int]] = {}
        self._name_to_item: dict[str, int] = {}
        self._vehicles: dict[int, _Vehicle] = {}
        self._riders: dict[object, tuple[str, object]] = {}
        self._living_riders: dict[object, list] = {}
        self._camel_dash_cd: dict[object, float] = {}
        self._storage_sessions: dict[object, _VehicleStorageSession] = {}
        self._worker = None
        self._coal_id = -1
        self._charcoal_id = -1
        self._flint_id = -1
        self._fire_charge_id = -1

    def setup(self, context) -> None:
        server = context.server
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if server.has_service("vehicles") or hasattr(server, "_vehicles"):
            raise ValueError("only one vehicles module may be installed")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        gdata = self.inventory.data

        self._item_map.clear()
        self._name_to_item.clear()
        for name, etype in _BOAT_TYPES.items():
            try:
                iid = gdata.item_id(name)
            except ValueError:
                continue
            self._item_map[iid] = (name, etype)
            self._name_to_item[name] = iid

        def _try(n: str) -> int:
            try:
                return gdata.item_id(n)
            except ValueError:
                return -1

        self._coal_id = _try("coal")
        self._charcoal_id = _try("charcoal")
        self._flint_id = _try("flint_and_steel")
        self._fire_charge_id = _try("fire_charge")

        server._vehicles = self
        context.provide("vehicles", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        context.on(InventoryPacketEvent, self.on_storage_packet, priority=-62)
        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-20)
        context.on(PacketReceiveEvent, self.on_raw_packet, priority=-53)
        context.on(PlayerViewEvent, self.on_view, priority=15)
        context.on(PlayerLeaveEvent, self._on_rider_gone, priority=-20)
        context.on(PlayerDeathEvent, self._on_rider_gone, priority=-20)
        context.on(PlayerWorldResetEvent, self._on_rider_gone, priority=-20)
        context.on(PlayerWorldChangedEvent, self._on_rider_gone, priority=-20)

    def _clear(self) -> None:
        self._active = False
        if self.server is not None and getattr(self.server, "_vehicles", None) is self:
            delattr(self.server, "_vehicles")
        self._vehicles.clear()
        self._riders.clear()
        self._living_riders.clear()
        self._camel_dash_cd.clear()
        self._storage_sessions.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, inst) -> None:
        for eid, v in tuple(self._vehicles.items()):
            if v.instance is inst:
                v.alive = False
                for rider in tuple(v.passengers):
                    self._riders.pop(rider, None)
                v.passengers.clear()
                self._vehicles.pop(eid, None)
        for ent, riders in tuple(self._living_riders.items()):
            if ent.instance is inst:
                for rider in tuple(riders):
                    self._riders.pop(rider, None)
                self._living_riders.pop(ent, None)
                self._camel_dash_cd.pop(ent, None)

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
        if not (self._active and self.auto_tick and self._vehicles and self._worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="voidmc-vehicles")
        self._worker.add_done_callback(lambda t: setattr(self, "_worker", None) if self._worker is t else None)

    async def _run(self) -> None:
        try:
            while self._active and self._vehicles:
                start = self.clock()
                await self.step()
                if self._active and self._vehicles:
                    await asyncio.sleep(max(0.0, 0.05 - (self.clock() - start)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    # ------------------------------------------------------------------ Spawn, Mount & Dismount
    async def spawn_vehicle(
        self, world, kind: str, pos: tuple[float, float, float], *, yaw: float = 0.0
    ) -> _Vehicle | None:
        if not self._active or self.server.instances.get(world.name) is not world:
            return None
        if len(self._vehicles) >= self.max_vehicles:
            return None
        etype = _BOAT_TYPES.get(kind)
        if etype is None:
            raise ValueError(f"unknown vehicle kind: {kind!r}")
        eid = self.server.next_entity_id()
        storage = None
        if kind in _CHEST_VEHICLES:
            storage = [None] * 27
        elif kind == "hopper_minecart":
            storage = [None] * 5
        v = _Vehicle(
            entity_id=eid,
            uuid=uuid_lib.uuid4(),
            kind=kind,
            entity_type=etype,
            instance=world,
            x=float(pos[0]),
            y=float(pos[1]),
            z=float(pos[2]),
            yaw=float(yaw),
            is_boat=(not kind.endswith("minecart")),
            storage=storage,
        )
        self._vehicles[eid] = v
        pkt = SpawnEntity(eid, v.uuid, etype, v.x, v.y, v.z, angle_byte(v.yaw), 0, object_data=0)
        cx, cz = math.floor(v.x) // 16, math.floor(v.z) // 16
        for viewer in tuple(world.players):
            if viewer.instance is world and viewer.connection.play_joined and not viewer.connection.closing and viewer.has_chunk(cx, cz):
                if await self._send_to(viewer, pkt):
                    v.viewers.add(viewer)
        self._ensure_worker()
        return v

    def vehicle_storage_at(self, world, pos: tuple[int, int, int]) -> list | None:
        """Return mutable storage list for chest/hopper minecart at or right inside block pos."""
        bx, by, bz = pos
        for v in self._vehicles.values():
            if v.alive and v.instance is world and v.storage is not None and not v.is_boat:
                if abs(v.x - (bx + 0.5)) <= 0.75 and abs(v.z - (bz + 0.5)) <= 0.75 and abs(v.y - by) <= 0.8:
                    return v.storage
        return None

    async def open_vehicle_storage(self, player, vehicle: _Vehicle) -> bool:
        if not self._active or not vehicle.alive or vehicle.storage is None or player in self._storage_sessions:
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None or player.instance is not vehicle.instance:
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        is_hopper = vehicle.kind == "hopper_minecart"
        menu_id = 16 if is_hopper else 2
        title = nbt.translated_component("entity.minecraft.hopper_minecart" if is_hopper else ("entity.minecraft.chest_minecart" if not vehicle.is_boat else "container.chest"))
        sess = _VehicleStorageSession(player, inv, vehicle, window, menu_id)
        self._storage_sessions[player] = sess
        try:
            await self._send_to(player, OpenScreen(window, menu_id, title))
            await self._send_to(player, ContainerContent(sess.state, tuple(vehicle.storage) + tuple(inv.slots[9:45]), inv.cursor, window))
        except Exception:
            await self.close_vehicle_storage(player, send=False)
            return False
        return True

    async def close_vehicle_storage(self, player, *, send: bool = True) -> None:
        sess = self._storage_sessions.pop(player, None)
        if sess is None:
            return
        self.inventory.release_menu(player, self, sess.window)
        if send and not player.connection.closing:
            await self._send_to(player, CloseScreen(sess.window))
            await self.inventory.refresh_inventory(player)

    async def on_storage_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, pkt = event.player, event.inventory, event.packet
        sess = self._storage_sessions.get(player)
        if sess is None:
            return
        if isinstance(pkt, CloseContainer) and pkt.window == sess.window:
            event.handled = True
            await self.close_vehicle_storage(player, send=False)
            return
        if isinstance(pkt, ContainerClick) and pkt.window == sess.window:
            event.handled = True
            if pkt.state != sess.state or not sess.vehicle.alive:
                if not sess.vehicle.alive:
                    await self.close_vehicle_storage(player)
                else:
                    await self._send_to(player, ContainerContent(sess.state, tuple(sess.vehicle.storage) + tuple(inv.slots[9:45]), inv.cursor, sess.window))
                return
            plan = _VehicleStoragePlan(sess)
            if plan.click(pkt.slot, pkt.button, pkt.mode, self.inventory.data):
                sz = plan.size
                sess.vehicle.storage[:] = plan.slots[:sz]
                inv.slots[9:45] = plan.slots[sz:sz + 36]
                inv.cursor = plan.cursor
                sess.state = (sess.state + 1) & 0x7FFFFFFF
                sess.drag, sess.drag_slots = plan.drag, plan.drag_slots
                inv.bump()
                await self._send_to(player, ContainerContent(sess.state, tuple(plan.slots), inv.cursor, sess.window))

    async def mount_vehicle(self, player, vehicle: _Vehicle) -> bool:
        if not self._active or not vehicle.alive or player.instance is not vehicle.instance:
            return False
        if vehicle.kind not in _RIDEABLE_VEHICLES:
            return False
        cap = 2 if vehicle.is_boat else 1
        if len(vehicle.passengers) >= cap or player in vehicle.passengers:
            return False
        if player in self._riders:
            await self.dismount(player)
        vehicle.passengers.append(player)
        self._riders[player] = ("vehicle", vehicle)
        pkt = SetPassengers(vehicle.entity_id, tuple(p.entity_id for p in vehicle.passengers))
        await self._send_to(player, pkt)
        for v in tuple(vehicle.viewers):
            if v is not player:
                await self._send_to(v, pkt)
        return True

    async def mount_living(self, player, entity) -> bool:
        """Mount a player on a saddled living entity (horse/donkey/mule/camel)."""
        if not self._active or entity.dead or player.instance is not entity.instance:
            return False
        if player in self._riders:
            await self.dismount(player)
        riders = self._living_riders.setdefault(entity, [])
        cap = 2 if entity.kind.name == "camel" else 1
        if len(riders) >= cap or player in riders:
            return False
        riders.append(player)
        self._riders[player] = ("living", entity)
        pkt = SetPassengers(entity.entity_id, tuple(p.entity_id for p in riders))
        for p in tuple(entity.instance.players):
            if p.instance is entity.instance and p.connection.play_joined and not p.connection.closing:
                await self._send_to(p, pkt)
        return True

    async def dismount(self, player) -> bool:
        entry = self._riders.pop(player, None)
        if entry is None:
            return False
        kind, obj = entry
        if kind == "vehicle":
            if player in obj.passengers:
                obj.passengers.remove(player)
            pkt = SetPassengers(obj.entity_id, tuple(p.entity_id for p in obj.passengers))
            await self._send_to(player, pkt)
            for v in tuple(obj.viewers):
                if v is not player:
                    await self._send_to(v, pkt)
            return True
        riders = self._living_riders.get(obj)
        if riders is not None and player in riders:
            riders.remove(player)
            pkt = SetPassengers(obj.entity_id, tuple(p.entity_id for p in riders))
            for p in tuple(obj.instance.players):
                if p.instance is obj.instance and p.connection.play_joined and not p.connection.closing:
                    await self._send_to(p, pkt)
            if not riders:
                self._living_riders.pop(obj, None)
                self._camel_dash_cd.pop(obj, None)
        return True

    async def camel_dash(self, player, boost: int = 100) -> bool:
        """Trigger Camel forward dash with 2.75s cooldown when driven by front rider."""
        if not self._active:
            return False
        entry = self._riders.get(player)
        if entry is None or entry[0] != "living":
            return False
        entity = entry[1]
        if entity.dead or entity.kind.name != "camel" or entity.instance is not player.instance:
            return False
        riders = self._living_riders.get(entity)
        if not riders or riders[0] is not player:
            return False
        now = self.clock()
        if now < self._camel_dash_cd.get(entity, 0.0):
            return False
        self._camel_dash_cd[entity] = now + 2.75
        scale = max(0.3, min(1.0, (boost if boost > 0 else 100) / 100.0))
        yr = math.radians(player.rotation[0])
        impulse = (-math.sin(yr) * 1.42 * scale, 0.42, math.cos(yr) * 1.42 * scale)
        motion = self.server.service("living_physics") if self.server is not None else None
        if motion is not None and motion.tracked(entity):
            motion.push(entity, impulse)
        else:
            vx, vy, vz = entity.velocity
            entity._velocity = (vx + impulse[0], vy + impulse[1], vz + impulse[2])
        pkt = NamedSound("minecraft:entity.camel.dash", 7, entity.position, 1.0, 1.0)
        for peer in tuple(entity.instance.players):
            if peer.instance is entity.instance and peer.connection.play_joined and not peer.connection.closing:
                await self._send_to(peer, pkt)
        return True

    async def destroy_vehicle(self, vehicle: _Vehicle, *, drop_item: bool = True) -> None:
        if vehicle.entity_id not in self._vehicles:
            return
        vehicle.alive = False
        self._vehicles.pop(vehicle.entity_id, None)
        for p, s in tuple(self._storage_sessions.items()):
            if s.vehicle is vehicle:
                await self.close_vehicle_storage(p)
        for rider in tuple(vehicle.passengers):
            await self.dismount(rider)
        rm = RemoveEntities((vehicle.entity_id,))
        for v in tuple(vehicle.viewers):
            await self._send_to(v, rm)
        vehicle.viewers.clear()
        if drop_item and self.items is not None and self.items._active:
            iid = self._name_to_item.get(vehicle.kind)
            if iid is not None:
                try:
                    await self.items.spawn(vehicle.instance, ItemStack(iid, 1), (vehicle.x, vehicle.y + 0.2, vehicle.z), (0.0, 0.1, 0.0))
                except MemoryError:
                    pass
            if vehicle.storage:
                for st in vehicle.storage:
                    if st is not None:
                        try:
                            await self.items.spawn(vehicle.instance, st, (vehicle.x, vehicle.y + 0.2, vehicle.z), (0.0, 0.1, 0.0))
                        except MemoryError:
                            break

    # ------------------------------------------------------------------ Events & Packets
    async def on_view(self, event: PlayerViewEvent) -> None:
        if not self._active:
            return
        player = event.player
        world = player.instance
        if world is None:
            return
        for v in tuple(self._vehicles.values()):
            if v.instance is not world or not v.alive:
                continue
            cx, cz = math.floor(v.x) // 16, math.floor(v.z) // 16
            if player not in v.viewers and player.has_chunk(cx, cz):
                pkt = SpawnEntity(v.entity_id, v.uuid, v.entity_type, v.x, v.y, v.z, angle_byte(v.yaw), 0, object_data=0)
                if await self._send_to(player, pkt):
                    v.viewers.add(player)
                    if v.passengers:
                        await self._send_to(player, SetPassengers(v.entity_id, tuple(p.entity_id for p in v.passengers)))

    async def _on_rider_gone(self, event) -> None:
        await self.close_vehicle_storage(event.player, send=False)
        await self.dismount(event.player)
        for v in self._vehicles.values():
            v.viewers.discard(event.player)

    async def on_raw_packet(self, event: PacketReceiveEvent) -> None:
        if (
            not self._active
            or event.cancelled
            or event.connection.state is not State.PLAY
            or not getattr(event.connection, "play_joined", False)
        ):
            return
        pkt = event.packet
        play = getattr(event.connection, "play", None)
        player = getattr(play, "player", None)
        if player is None or player.instance is None:
            return

        if isinstance(pkt, PlayerAction) and pkt.action == PlayerAction.OPEN_INVENTORY:
            entry = self._riders.get(player)
            if entry is not None and entry[0] == "vehicle" and entry[1].storage is not None:
                await self.open_vehicle_storage(player, entry[1])
            return

        if isinstance(pkt, PlayerAction) and pkt.action == PlayerAction.START_RIDING_JUMP:
            await self.camel_dash(player, pkt.jump_boost)
            return

        if isinstance(pkt, PlayerInput):
            if pkt.inputs & 32 and player in self._riders:
                await self.dismount(player)
            else:
                entry = self._riders.get(player)
                if entry is not None and entry[0] == "vehicle" and not entry[1].is_boat and entry[1].passengers[0] is player:
                    cart = entry[1]
                    fwd = 1 if (pkt.inputs & 1) else (-1 if (pkt.inputs & 2) else 0)
                    if fwd != 0 and abs(cart.vx) + abs(cart.vz) < 0.04:
                        yr = math.radians(player.rotation[0])
                        cart.vx += -math.sin(yr) * 0.08 * fwd
                        cart.vz += math.cos(yr) * 0.08 * fwd
            return

        if isinstance(pkt, SteerBoat):
            event.cancelled = True
            entry = self._riders.get(player)
            if entry is not None and entry[0] == "vehicle" and entry[1].is_boat and entry[1].passengers[0] is player:
                entry[1].paddles = (pkt.left_paddle, pkt.right_paddle)
            return

        if isinstance(pkt, ServerboundVehicleMove):
            event.cancelled = True
            entry = self._riders.get(player)
            if entry is None:
                return
            kind, obj = entry
            if not (all(math.isfinite(val) for val in (pkt.x, pkt.y, pkt.z, pkt.yaw, pkt.pitch)) and abs(pkt.x) < 30_000_000 and abs(pkt.z) < 30_000_000):
                return
            if kind == "vehicle":
                if not obj.passengers or obj.passengers[0] is not player or not obj.is_boat:
                    return
                dist = math.dist((obj.x, obj.y, obj.z), (pkt.x, pkt.y, pkt.z))
                if dist > 12.0:
                    await self._send_to(player, ClientboundVehicleMove(obj.x, obj.y, obj.z, obj.yaw, obj.pitch))
                    return
                obj.vx, obj.vy, obj.vz = pkt.x - obj.x, pkt.y - obj.y, pkt.z - obj.z
                obj.x, obj.y, obj.z, obj.yaw, obj.pitch = pkt.x, pkt.y, pkt.z, pkt.yaw, pkt.pitch
                obj.on_ground = pkt.on_ground
                sync = EntityPositionSync(obj.entity_id, obj.x, obj.y, obj.z, obj.yaw, obj.pitch, obj.on_ground, obj.vx, obj.vy, obj.vz)
                for p in obj.passengers:
                    if hasattr(p, "_handler"):
                        p._handler.x, p._handler.y, p._handler.z = obj.x, obj.y, obj.z
                for viewer in tuple(obj.viewers):
                    if viewer is not player:
                        await self._send_to(viewer, sync)
            else:
                riders = self._living_riders.get(obj, ())
                if not riders or riders[0] is not player or self.entities is None or not self.entities.contains(obj):
                    return
                dist = math.dist(obj.position, (pkt.x, pkt.y, pkt.z))
                if dist > 12.0:
                    ox, oy, oz = obj.position
                    oyaw, opitch = obj.rotation
                    await self._send_to(player, ClientboundVehicleMove(ox, oy, oz, oyaw, opitch))
                    return
                if hasattr(player, "_handler"):
                    player._handler.x, player._handler.y, player._handler.z = pkt.x, pkt.y, pkt.z
                await self.entities.move(obj, (pkt.x, pkt.y, pkt.z), rotation=(pkt.yaw, pkt.pitch))
            return

        if isinstance(pkt, Attack):
            v = self._vehicles.get(pkt.entity_id)
            if v is not None and v.instance is player.instance and player.game_mode != 3 and player.can_interact:
                if math.dist(player.position, (v.x, v.y, v.z)) <= 6.5:
                    event.cancelled = True
                    await self.destroy_vehicle(v, drop_item=(player.game_mode == 0))

    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, pkt = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv or not player.can_interact or player.game_mode == 3:
            return

        if isinstance(pkt, EntityInteract):
            v = self._vehicles.get(pkt.entity_id)
            if v is not None and v.instance is player.instance:
                event.handled = True
                if math.dist(player.position, (v.x, v.y, v.z)) <= 6.0:
                    slot = 45 if pkt.hand else 36 + inv.selected
                    item = inv.slots[slot]
                    if v.kind == "furnace_minecart" and item is not None and item.item_id in (self._coal_id, self._charcoal_id):
                        if player.game_mode == 0:
                            inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                            inv.bump()
                            await self.inventory.sync_player_slot(player, slot)
                        v.fuel_ticks = min(32000, v.fuel_ticks + 3600)
                        dx, dz = v.x - player.position[0], v.z - player.position[2]
                        hd = max(0.1, math.hypot(dx, dz))
                        v.vx, v.vz = dx / hd * 0.2, dz / hd * 0.2
                        meta = EntityMetadata(v.entity_id, ((13, 8, True),))
                        for viewer in tuple(v.viewers):
                            await self._send_to(viewer, meta)
                    elif v.kind == "tnt_minecart" and item is not None and item.item_id in (self._flint_id, self._fire_charge_id):
                        if v.tnt_fuse < 0:
                            v.tnt_fuse = 80
                    elif v.storage is not None and (inv.sneaking or v.kind not in _RIDEABLE_VEHICLES):
                        await self.open_vehicle_storage(player, v)
                    elif not inv.sneaking:
                        await self.mount_vehicle(player, v)
            return

        if isinstance(pkt, UseItem) and pkt.hand in (0, 1):
            slot = 45 if pkt.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is None or item.item_id not in self._item_map:
                return
            kind, _ = self._item_map[item.item_id]
            if kind == "minecart":
                return
            # Place boat on water surface along eye ray
            world = player.instance
            px, py, pz = player.position
            yaw, pitch = player.rotation
            yr, pr = math.radians(yaw), math.radians(pitch)
            dx, dy, dz = -math.sin(yr) * math.cos(pr), -math.sin(pr), math.cos(yr) * math.cos(pr)
            for t in range(1, 21):
                sx, sy, sz = px + dx * (t * 0.25), py + 1.62 + dy * (t * 0.25), pz + dz * (t * 0.25)
                bx, by, bz = math.floor(sx), math.floor(sy), math.floor(sz)
                if world.encoder.min_y <= by < world.encoder.min_y + world.encoder.height:
                    if self._interactions.block(world.get_block(bx, by, bz)).name == "water":
                        event.handled = True
                        if player.game_mode == 0:
                            inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                            inv.bump()
                            await self.inventory.refresh_inventory(player)
                        await self.spawn_vehicle(world, kind, (sx, float(by + 1), sz), yaw=yaw)
                        await self._send_to(player, BlockAck(pkt.sequence))
                        return
            return

        if isinstance(pkt, UseItemOn) and pkt.hand in (0, 1):
            slot = 45 if pkt.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is None or item.item_id not in self._item_map:
                return
            kind, _ = self._item_map[item.item_id]
            world = player.instance
            if not self.inventory.in_view(player, pkt.location) or not self.inventory.reachable(player, pkt.location):
                return
            pos = pkt.location
            st = world.get_block(*pos)
            bname = self._interactions.block(st).name
            if kind.endswith("minecart"):
                if bname not in _RAIL_NAMES:
                    return
                spos = (pos[0] + 0.5, pos[1] + 0.0625, pos[2] + 0.5)
            else:
                fx = (0, 0, 0, 0, -1, 1)[pkt.face]
                fy = (-1, 1, 0, 0, 0, 0)[pkt.face]
                fz = (0, 0, -1, 1, 0, 0)[pkt.face]
                ax, ay, az = pos[0] + fx, pos[1] + fy, pos[2] + fz
                if world.get_block(ax, ay, az) != 0 and self._interactions.block(world.get_block(ax, ay, az)).name != "water":
                    return
                spos = (ax + 0.5, float(ay), az + 0.5)
            event.handled = True
            try:
                if player.game_mode == 0:
                    inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                    inv.bump()
                    await self.inventory.refresh_inventory(player)
                await self.spawn_vehicle(world, kind, spos, yaw=player.rotation[0])
                await broadcast_block_sound(world, pos, ("minecraft:block.wood.place", 8, 1.0, 1.0, 16.0))
            finally:
                await self._send_to(player, BlockAck(pkt.sequence))

    # ------------------------------------------------------------------ 20 Hz Boat Buoyancy & Minecart Rail Tick
    async def step(self) -> int:
        if not self._active:
            return 0
        count = 0
        for eid, v in tuple(self._vehicles.items()):
            world = v.instance
            if not v.alive or self.server.instances.get(world.name) is not world:
                self._vehicles.pop(eid, None)
                continue
            count += 1
            if v.is_boat:
                # Apply gentle water buoyancy when unmanned
                if not v.passengers:
                    bx, by, bz = math.floor(v.x), math.floor(v.y), math.floor(v.z)
                    in_water = self._interactions.block(world.get_block(bx, by, bz)).name == "water"
                    below_water = self._interactions.block(world.get_block(bx, by - 1, bz)).name == "water"
                    if in_water:
                        v.vy = min(0.06, v.vy + 0.04)
                    elif below_water and v.y - by < 0.15:
                        v.vy = 0.0
                    elif world.get_block(bx, math.floor(v.y - 0.05), bz) == 0:
                        v.vy = max(-0.8, v.vy - 0.04)
                    else:
                        v.vy = 0.0
                    if abs(v.vy) > 1e-4 or abs(v.vx) > 1e-4 or abs(v.vz) > 1e-4:
                        v.x += v.vx
                        v.y += v.vy
                        v.z += v.vz
                        v.vx *= 0.85
                        v.vz *= 0.85
                        sync = EntityPositionSync(eid, v.x, v.y, v.z, v.yaw, v.pitch, False, v.vx, v.vy, v.vz)
                        for viewer in tuple(v.viewers):
                            await self._send_to(viewer, sync)
                continue

            # Minecart rail physics
            bx, by, bz = math.floor(v.x), math.floor(v.y), math.floor(v.z)
            st = world.get_block(bx, by, bz)
            blk = self._interactions.block(st)
            if blk.name not in _RAIL_NAMES and by - 1 >= world.encoder.min_y:
                below_st = world.get_block(bx, by - 1, bz)
                below_blk = self._interactions.block(below_st)
                if below_blk.name in _RAIL_NAMES:
                    by -= 1
                    st, blk = below_st, below_blk
            if blk.name in _RAIL_NAMES:
                props = blk.properties(st)
                shape = props.get("shape", "north_south")
                dirs = _RAIL_VECTORS.get(shape, ((0, 0, -1), (0, 0, 1)))
                if blk.name == "powered_rail":
                    if props.get("powered"):
                        spd = math.hypot(v.vx, v.vz)
                        if spd < 1e-4:
                            # Boost along rail axis away from solid block if present, else dirs[1]
                            d = dirs[1]
                            if any(self._interactions.boxes(world.get_block(bx + d[0], by + d[1], bz + d[2]))):
                                d = dirs[0]
                            v.vx, v.vz = d[0] * 0.4, d[2] * 0.4
                        else:
                            scale = min(0.4, (spd + 0.06)) / spd
                            v.vx *= scale
                            v.vz *= scale
                    else:
                        v.vx *= 0.5
                        v.vz *= 0.5
                elif blk.name == "detector_rail":
                    mech = getattr(self.server, "_mechanisms", None)
                    if mech is not None and mech._active:
                        mech.on_entity_contact(v, "items")
                elif blk.name == "activator_rail" and props.get("powered"):
                    for rider in tuple(v.passengers):
                        await self.dismount(rider)
                    if v.kind == "tnt_minecart" and v.tnt_fuse < 0:
                        v.tnt_fuse = 80

                # Furnace minecart fuel propulsion
                if v.kind == "furnace_minecart" and v.fuel_ticks > 0:
                    v.fuel_ticks -= 1
                    spd = math.hypot(v.vx, v.vz)
                    if spd < 0.2 and (v.vx or v.vz):
                        sc = 0.2 / spd
                        v.vx *= sc
                        v.vz *= sc
                    if v.fuel_ticks == 0:
                        meta = EntityMetadata(eid, ((13, 8, False),))
                        for viewer in tuple(v.viewers):
                            await self._send_to(viewer, meta)

                # Project velocity onto rail segment and clamp vertical y to rail track
                d0, d1 = dirs
                # Choose exit direction best aligned with velocity
                dot0 = v.vx * d0[0] + v.vz * d0[2]
                dot1 = v.vx * d1[0] + v.vz * d1[2]
                chosen = d0 if dot0 > dot1 else d1
                horiz_len = max(1e-4, math.hypot(chosen[0], chosen[2]))
                speed = math.hypot(v.vx, v.vz) * (0.98 if v.kind == "furnace_minecart" and v.fuel_ticks > 0 else 0.96)
                if chosen[1] > 0:
                    speed = max(0.0, speed - 0.015)
                v.vx = chosen[0] / horiz_len * speed
                v.vz = chosen[2] / horiz_len * speed
                v.x += v.vx
                v.z += v.vz
                if shape.startswith("ascending_"):
                    v.y = by + 0.5
                else:
                    v.y = by + 0.0625
                v.on_ground = True
            else:
                if v.kind == "tnt_minecart" and math.hypot(v.vx, v.vz) > 0.4 and v.tnt_fuse < 0:
                    v.tnt_fuse = 80
                v.vy = max(-0.8, v.vy - 0.04) if world.get_block(bx, math.floor(v.y - 0.05), bz) == 0 else 0.0
                v.vx *= 0.85
                v.vz *= 0.85
                v.x += v.vx
                v.y += v.vy
                v.z += v.vz
                v.on_ground = v.vy == 0.0

            # Hopper minecart item entity suction (blocked on powered activator rail)
            if v.kind == "hopper_minecart" and not (blk.name == "activator_rail" and blk.properties(st).get("powered")):
                if v.hopper_cooldown > 0:
                    v.hopper_cooldown -= 1
                if self.items is not None and self.items._active and v.storage is not None:
                    for it in tuple(getattr(self.items, "_items", {}).values()):
                        if it.instance is world and math.dist(it.position, (v.x, v.y, v.z)) <= 1.25:
                            stack = it.stack
                            placed = False
                            max_st = max(1, int(self.inventory.data.item_stacks[stack.item_id]))
                            for idx, cur in enumerate(v.storage):
                                if cur is not None and cur.same_item(stack) and cur.count < max_st:
                                    add = min(stack.count, max_st - cur.count)
                                    v.storage[idx] = cur.with_count(cur.count + add)
                                    rem = None if add >= stack.count else stack.with_count(stack.count - add)
                                    self.items._automation_take(it, rem)
                                    await self.items.refresh(instance=world)
                                    placed = True
                                    break
                            if not placed:
                                for idx, cur in enumerate(v.storage):
                                    if cur is None:
                                        v.storage[idx] = stack
                                        self.items._automation_take(it, None)
                                        await self.items.refresh(instance=world)
                                        break

            # TNT minecart fuse & detonation
            if v.kind == "tnt_minecart":
                if v.tnt_fuse < 0 and blk.name in ("fire", "soul_fire", "lava"):
                    v.tnt_fuse = 80
                if v.tnt_fuse > 0:
                    v.tnt_fuse -= 1
                elif v.tnt_fuse == 0:
                    v.tnt_fuse = -1
                    speed = math.hypot(v.vx, v.vz)
                    pos = (v.x, v.y, v.z)
                    await self.destroy_vehicle(v, drop_item=False)
                    exp = getattr(self.server, "_explosions", None) or self.server.service("explosions")
                    if exp is not None and exp._active:
                        await exp.explode(world, pos, min(6.0, 4.0 + speed * 2.0))
                    continue

            if abs(v.vx) > 1e-4 or abs(v.vy) > 1e-4 or abs(v.vz) > 1e-4 or v.passengers:
                for p in v.passengers:
                    if hasattr(p, "_handler"):
                        p._handler.x, p._handler.y, p._handler.z = v.x, v.y, v.z
                sync = EntityPositionSync(eid, v.x, v.y, v.z, v.yaw, v.pitch, v.on_ground, v.vx, v.vy, v.vz)
                for viewer in tuple(v.viewers):
                    await self._send_to(viewer, sync)
        return count

    async def close(self) -> None:
        self._active = False
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        for v in tuple(self._vehicles.values()):
            await self.destroy_vehicle(v, drop_item=False)
        for p in tuple(self._riders):
            await self.dismount(p)
        self._clear()
