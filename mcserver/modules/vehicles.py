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
from ..protocol.packets.protocol_extra import ClientboundVehicleMove, EntityTeleport, ServerboundVehicleMove, SetPassengers, SteerBoat
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from ..world.fire import fluid_data, fluid_height
from ..world.item_physics import ItemPhysics
from ..world.vehicle_motion import RAIL_NAMES, RAIL_VECTORS, follow_rail
from .block_interaction import broadcast_block_sound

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
# EntityType dimensions from the 26.1 Java registry, including float rounding.
_BOAT_SIZE = (1.375, 0.5625)
_MINECART_SIZE = (0.9800000190734863, 0.699999988079071)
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

@dataclass(slots=True, eq=False)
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
    travelling: bool = False
    parked_at: tuple | None = None

    @property
    def rotation(self):
        return self.yaw, self.pitch

    @property
    def velocity(self):
        return self.vx, self.vy, self.vz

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

    @property
    def container(self):
        return self.vehicle.container_obj


@dataclass(slots=True)
class _CartStorage:
    """Shared container interface, allocated on the first menu or hopper access."""
    owner: object
    vehicle: _Vehicle

    @property
    def _slots(self):
        return self.vehicle.storage

    def _apply_slots(self, changes):
        for index, item in changes:
            self.vehicle.storage[index] = item
        self.owner._storage_changed(self.vehicle)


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
        self._awake = {}
        self._parked = {}
        self._parked_hoppers = 0
        self._unwatch_blocks = None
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
        self._boat_body = ItemPhysics(*_BOAT_SIZE)
        self._cart_body = ItemPhysics(*_MINECART_SIZE)
        self._fluids = fluid_data()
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
        for vehicle in tuple(self._vehicles.values()):
            self._suspend(vehicle)
        self._awake.clear()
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
                self._suspend(v)
                if (gateways := getattr(self.server, "_gateway_contacts", None)) is not None:
                    gateways.forget(v)
                for rider in tuple(v.passengers):
                    self._riders.pop(rider, None)
                v.passengers.clear()
                v.container_obj = None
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

    def _unpark(self, vehicle):
        key = vehicle.parked_at
        if key is None:
            return
        vehicle.parked_at = None
        column = self._parked[key]
        column.discard(vehicle)
        if not column:
            del self._parked[key]
        if vehicle.kind == "hopper_minecart":
            self._parked_hoppers -= 1
            if not self._parked_hoppers and self.items is not None:
                if getattr(self.items, "_cart_contact", None) == self._item_changed:
                    del self.items._cart_contact
        if not self._parked and self._unwatch_blocks is not None:
            self._unwatch_blocks()
            self._unwatch_blocks = None

    def _suspend(self, vehicle):
        self._awake.pop(vehicle.entity_id, None)
        self._unpark(vehicle)

    def wake(self, vehicle):
        """Resume automatic movement after an external impulse or storage change."""
        if not self.auto_tick or not self._gateway_eligible(vehicle):
            return
        self._unpark(vehicle)
        if vehicle.is_boat and vehicle.passengers:
            return
        self._awake[vehicle.entity_id] = vehicle
        self._ensure_worker()

    def _park(self, vehicle):
        if not self.auto_tick or not vehicle.alive or vehicle.parked_at is not None:
            return
        vehicle.vx = vehicle.vy = vehicle.vz = 0.
        self._awake.pop(vehicle.entity_id, None)
        key = vehicle.instance, math.floor(vehicle.x)//16, math.floor(vehicle.z)//16
        self._parked.setdefault(key,set()).add(vehicle)
        vehicle.parked_at = key
        if self._unwatch_blocks is None:
            self._unwatch_blocks = self.server.observe_block_commits(self._blocks_changed)
        if vehicle.kind == "hopper_minecart":
            self._parked_hoppers += 1
            if self.items is not None and self._parked_hoppers == 1:
                self.items._cart_contact = self._item_changed

    def _blocks_changed(self, world, changes, reset):
        if changes is None:
            if reset is not None:
                for v in tuple(self._parked.get((world,*reset),())):
                    self.wake(v)
            else:
                for v in tuple(self._vehicles.values()):
                    if v.instance is world and v.parked_at is not None:
                        self.wake(v)
            return
        for x, y, z, _ in changes:
            column = self._parked.get((world,x//16,z//16))
            if column:
                for v in tuple(column):
                    if math.floor(v.x)==x and math.floor(v.z)==z and abs(math.floor(v.y)-y)<=1:
                        self.wake(v)

    def _item_changed(self, item):
        # A dropped stack may reach a cart on the other side of a chunk boundary.
        for cx in range(math.floor(item.x-1.25)//16, math.floor(item.x+1.25)//16+1):
            for cz in range(math.floor(item.z-1.25)//16, math.floor(item.z+1.25)//16+1):
                for v in tuple(self._parked.get((item.instance,cx,cz),())):
                    if v.kind=="hopper_minecart" and math.dist(v.position,item.position)<=1.25:
                        self.wake(v)

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._awake and self._worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="voidmc-vehicles")
        self._worker.add_done_callback(lambda t: setattr(self, "_worker", None) if self._worker is t else None)

    async def _run(self) -> None:
        try:
            while self._active and self._awake:
                start = self.clock()
                await self.step()
                if self._active and self._awake:
                    await asyncio.sleep(max(0.0, 0.05 - (self.clock() - start)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    # ------------------------------------------------------------------ Spawn, Mount & Dismount
    async def spawn_vehicle(
        self, world, kind: str, pos: tuple[float, float, float], *, yaw: float = 0.0
    ) -> _Vehicle | None:
        v = self._create_vehicle(world, kind, pos, yaw)
        return await self._finish_spawn(v) if v is not None else None

    def _create_vehicle(self, world, kind, pos, yaw):
        if not self._active or self.server.instances.get(world.name) is not world:
            return None
        if len(self._vehicles) >= self.max_vehicles:
            return None
        etype = _BOAT_TYPES.get(kind)
        if etype is None:
            raise ValueError(f"unknown vehicle kind: {kind!r}")
        if (not all(math.isfinite(n) for n in (*pos, yaw)) or
                not world.encoder.min_y <= pos[1] < world.encoder.min_y+world.encoder.height):
            return None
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
        return v

    async def _finish_spawn(self, v):
        gateways = getattr(self.server, "_gateway_contacts", None)
        if gateways is None or not await self._try_gateway(v, gateways):
            for viewer in tuple(v.instance.players):
                await self._sync_viewer(v, viewer)
        if not v.alive:
            return None
        self._notify_hoppers(v)
        self.wake(v)
        return v

    @staticmethod
    def _gateway_size(vehicle):
        return _BOAT_SIZE if vehicle.is_boat else _MINECART_SIZE

    def _gateway_eligible(self, vehicle):
        return (self._active and vehicle.alive and self._vehicles.get(vehicle.entity_id) is vehicle
                and self.server.instances.get(vehicle.instance.name) is vehicle.instance)

    @staticmethod
    def _gateway_move(vehicle, point):
        vehicle.x, vehicle.y, vehicle.z = point
        vehicle.on_ground = False

    async def _try_gateway(self, v, gateways):
        if v.travelling or not gateways.notice(self, v, v.x, v.y, v.z, *self._gateway_size(v)):
            return False
        v.travelling = True
        try:
            if not await gateways.flush(self, v.instance, only=v.entity_id):
                return False
            # A remote storage menu must never continue to mutate a departed cart.
            if v.storage is not None:
                for player, session in tuple(self._storage_sessions.items()):
                    if session.vehicle is v and player not in v.passengers:
                        await self.close_vehicle_storage(player)
            if v.alive:
                self._notify_hoppers(v)
                await self._publish_motion(v, transition=True)
            return True
        finally:
            v.travelling = False

    @staticmethod
    def _visible(player, v):
        return (v.alive and player.instance is v.instance and player.connection.play_joined
                and not player.connection.closing and player.has_chunk(math.floor(v.x)//16, math.floor(v.z)//16))

    async def _sync_viewer(self, v, player, motion=None):
        if not self._visible(player, v):
            if player in v.viewers:
                v.viewers.discard(player)
                if player.instance is v.instance:
                    await self._send_to(player, RemoveEntities((v.entity_id,)))
            return
        if player in v.viewers:
            if motion is not None:
                await self._send_to(player, motion)
            return
        # Claim the spawn before the first await. A simultaneous view ACK must
        # not spawn the same vehicle twice.
        v.viewers.add(player)
        packet = SpawnEntity(v.entity_id, v.uuid, v.entity_type, v.x, v.y, v.z,
                             angle_byte(v.yaw), angle_byte(v.pitch), velocity=v.velocity)
        if not await self._send_to(player, packet):
            v.viewers.discard(player)
            return
        if v.passengers and player in v.viewers:
            await self._send_to(player, SetPassengers(v.entity_id, tuple(p.entity_id for p in v.passengers)))

    async def _publish_motion(self, v, *, crossed=False, transition=False, driver=None):
        viewers = v.instance.players if crossed or transition else v.viewers
        if not viewers:
            return
        packet = EntityPositionSync(v.entity_id, v.x, v.y, v.z, v.yaw, v.pitch, v.on_ground, *v.velocity)
        for player in tuple(viewers):
            if not v.alive:
                return
            sent = player is driver or (transition and player in v.passengers)
            await self._sync_viewer(v, player, None if sent else packet)

    def _storage_vehicle(self, world, pos):
        bx, by, bz = pos
        for v in self._vehicles.values():
            if v.alive and not v.travelling and v.instance is world and v.storage is not None and not v.is_boat:
                if abs(v.x-(bx+.5))<=.75 and abs(v.z-(bz+.5))<=.75 and abs(v.y-by)<=.8:
                    return v

    def vehicle_storage_at(self, world, pos):
        """Return the application's mutable cart inventory or None."""
        vehicle = self._storage_vehicle(world, pos)
        return vehicle.storage if vehicle is not None else None

    def _container(self, vehicle):
        if vehicle.container_obj is None:
            vehicle.container_obj = _CartStorage(self, vehicle)
        return vehicle.container_obj

    def hopper_storage(self, world, pos):
        vehicle = self._storage_vehicle(world, pos)
        return self._container(vehicle) if vehicle is not None else None

    def _notify_hoppers(self, vehicle):
        service = getattr(self.inventory, "_hopper_service", None)
        if service is not None and vehicle.storage is not None and not vehicle.is_boat:
            service.storage_changed((vehicle.instance, math.floor(vehicle.x), math.floor(vehicle.y), math.floor(vehicle.z)))

    def _storage_changed(self, vehicle):
        if vehicle.kind == "hopper_minecart":
            self.wake(vehicle)
        self._notify_hoppers(vehicle)
        for session in self._storage_sessions.values():
            if session.vehicle is vehicle:
                session.state = (session.state + 1) & 0x7fffffff
                session.drag, session.drag_slots = -1, 0

    async def _sync_storage(self, session):
        player = session.player
        if self._storage_sessions.get(player) is not session:
            return
        if self.inventory.menu_token(player) != (self, session.window):
            self._storage_sessions.pop(player, None)
            return
        if not self._visible(player, session.vehicle):
            await self.close_vehicle_storage(player)
            return
        inv = session.inventory
        slots = tuple(session.vehicle.storage) + tuple(inv.slots[9:45])
        await self._send_to(player, ContainerContent(session.state, slots, inv.cursor, session.window))

    async def _publish(self, container):
        for session in tuple(self._storage_sessions.values()):
            if session.vehicle is container.vehicle:
                await self._sync_storage(session)

    async def open_vehicle_storage(self, player, vehicle: _Vehicle) -> bool:
        if not self._active or not vehicle.alive or vehicle.storage is None or player in self._storage_sessions:
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None or player.instance is not vehicle.instance:
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        if not vehicle.alive or vehicle.travelling or not self._visible(player, vehicle):
            self.inventory.release_menu(player, self, window)
            return False
        is_hopper = vehicle.kind == "hopper_minecart"
        menu_id = 16 if is_hopper else 2
        title = nbt.translated_component("entity.minecraft.hopper_minecart" if is_hopper else ("entity.minecraft.chest_minecart" if not vehicle.is_boat else "container.chest"))
        self._container(vehicle)
        sess = _VehicleStorageSession(player, inv, vehicle, window, menu_id)
        self._storage_sessions[player] = sess
        try:
            await self._send_to(player, OpenScreen(window, menu_id, title))
            await self._sync_storage(sess)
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
            from .containers import _ClickPlan
            from .inventory import prepare_drops

            if sess.vehicle.travelling or not self._visible(player, sess.vehicle):
                await self.close_vehicle_storage(player)
                return
            if pkt.state != sess.state or self.inventory.menu_token(player) != (self, sess.window):
                sess.drag, sess.drag_slots = -1, 0
                await self._sync_storage(sess)
                return
            plan = _ClickPlan(sess)
            drops = []
            response = plan.click(pkt.slot, pkt.button, pkt.mode, self.inventory.data, drops=drops)
            if not response:
                sess.drag, sess.drag_slots = plan.drag, plan.drag_slots
                return
            batch = None
            if drops:
                revision = inv.state, sess.state, player.game_mode
                batch = await prepare_drops(player, inv, drops, "container_throw")
                if (batch is None or not batch.valid() or self._storage_sessions.get(player) is not sess
                        or self.inventory.menu_token(player) != (self, sess.window)
                        or revision != (inv.state, sess.state, player.game_mode)
                        or sess.vehicle.travelling or not self._visible(player, sess.vehicle)):
                    if batch is not None:
                        batch.abort()
                    await self._sync_storage(sess)
                    return
                batch.commit()
            size = plan.size
            sess.vehicle.storage[:] = plan.slots[:size]
            inv.slots[9:46] = plan.slots[size:]
            inv.cursor = plan.cursor
            inv.bump()
            self._storage_changed(sess.vehicle)
            sess.drag, sess.drag_slots = plan.drag, plan.drag_slots
            try:
                await self._publish(sess.container)
            finally:
                if batch is not None:
                    await batch.publish()

    async def mount_vehicle(self, player, vehicle: _Vehicle) -> bool:
        if not self._active or not vehicle.alive or player.instance is not vehicle.instance:
            return False
        if vehicle.kind not in _RIDEABLE_VEHICLES:
            return False
        cap = 2 if vehicle.is_boat and vehicle.storage is None else 1
        if len(vehicle.passengers) >= cap or player in vehicle.passengers:
            return False
        if player in self._riders:
            await self.dismount(player)
        vehicle.passengers.append(player)
        if vehicle.is_boat:
            self._suspend(vehicle)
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

    def gateway_riders(self, entity):
        """Snapshot the ordered seats, or reject a group that cannot move together."""
        kind = "vehicle" if isinstance(entity, _Vehicle) else "living"
        riders = tuple(entity.passengers if kind == "vehicle" else self._living_riders.get(entity, ()))
        for player in riders:
            if (player.instance is not entity.instance or not player.can_interact
                    or player._handler._pending_teleports or self._riders.get(player) != (kind, entity)):
                return None
        return riders

    async def move_gateway_riders(self, entity, riders, point):
        # Entity.sendTeleportTransitionToRidingPlayers in 26.1 sends relative
        # DELTA | ROTATION to the controller and an absolute snapshot to others.
        kind = "vehicle" if isinstance(entity, _Vehicle) else "living"
        # A rail cart has no controlling passenger. Its rider receives absolute state.
        controlled = kind == "living" or entity.is_boat
        driver = EntityTeleport(entity.entity_id, *point, flags=0x1f8) if controlled else None
        passenger = (EntityTeleport(entity.entity_id, *point, *entity.rotation, False, *entity.velocity)
                     if len(riders)>1 or not controlled else None)

        async def move(player, packet):
            if self._riders.get(player) != (kind, entity) or player.instance is not entity.instance:
                return
            try:
                await player._handler.teleport(*point, *player.rotation, preserve_velocity=True)
                if self._riders.get(player) == (kind, entity):
                    await self._send_to(player, packet)
            except (OSError, TimeoutError):
                await player.connection.close()

        if len(riders) == 1:
            await move(riders[0], driver if controlled else passenger)
        else:
            await asyncio.gather(move(riders[0], driver), move(riders[1], passenger))

    async def dismount(self, player) -> bool:
        entry = self._riders.pop(player, None)
        if entry is None:
            return False
        kind, obj = entry
        if kind == "vehicle":
            if player in obj.passengers:
                obj.passengers.remove(player)
                if not obj.passengers:
                    self.wake(obj)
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
        self._suspend(vehicle)
        if (gateways := getattr(self.server, "_gateway_contacts", None)) is not None:
            gateways.forget(vehicle)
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
        vehicle.container_obj = None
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
            await self._sync_viewer(v, player)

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
                        self.wake(cart)
            return

        if isinstance(pkt, SteerBoat):
            event.cancelled = True
            entry = self._riders.get(player)
            if entry is not None and entry[0] == "vehicle" and entry[1].is_boat and entry[1].passengers[0] is player:
                entry[1].paddles = (pkt.left_paddle, pkt.right_paddle)
            return

        if isinstance(pkt, ServerboundVehicleMove):
            event.cancelled = True
            if not player.can_interact or play._pending_teleports:
                return
            entry = self._riders.get(player)
            if entry is None:
                return
            kind, obj = entry
            if not (all(math.isfinite(val) for val in (pkt.x, pkt.y, pkt.z, pkt.yaw, pkt.pitch)) and abs(pkt.x) < 30_000_000 and abs(pkt.z) < 30_000_000):
                return
            if kind == "vehicle":
                if obj.travelling or not obj.passengers or obj.passengers[0] is not player or not obj.is_boat:
                    return
                dist = math.dist((obj.x, obj.y, obj.z), (pkt.x, pkt.y, pkt.z))
                if dist > 12.0 or not self._boat_path_clear(obj, pkt):
                    await self._send_to(player, ClientboundVehicleMove(obj.x, obj.y, obj.z, obj.yaw, obj.pitch))
                    return
                old_cx, old_cz = math.floor(obj.x)//16, math.floor(obj.z)//16
                obj.vx, obj.vy, obj.vz = pkt.x - obj.x, pkt.y - obj.y, pkt.z - obj.z
                obj.x, obj.y, obj.z, obj.yaw, obj.pitch = pkt.x, pkt.y, pkt.z, pkt.yaw, pkt.pitch
                obj.on_ground = pkt.on_ground
                gateways = getattr(self.server, "_gateway_contacts", None)
                if gateways is not None and await self._try_gateway(obj, gateways):
                    return
                if not obj.alive:
                    return
                crossed = math.floor(obj.x)//16 != old_cx or math.floor(obj.z)//16 != old_cz
                for p in tuple(obj.passengers):
                    p._handler.x, p._handler.y, p._handler.z = obj.x, obj.y, obj.z
                    if crossed:
                        await p._handler._update_chunks()
                await self._publish_motion(obj, crossed=crossed, driver=player)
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

    async def _place_vehicle(self, event, slot, kind, pos, sound_pos=None):
        player, inv = event.player, event.inventory
        world = player.instance
        event.handled = True
        try:
            # Reserve capacity and consume the stack before any network await.
            v = self._create_vehicle(world, kind, pos, player.rotation[0])
            if v is None:
                await self.inventory.refresh_inventory(player)
                return
            consume = player.game_mode == 0
            if consume:
                item = inv.slots[slot]
                inv.slots[slot] = item.with_count(item.count-1) if item.count > 1 else None
                inv.bump()
            spawned = await self._finish_spawn(v)
            if consume:
                await self.inventory.refresh_inventory(player)
            if spawned is not None and sound_pos is not None:
                await broadcast_block_sound(world, sound_pos, ("minecraft:block.wood.place", 8, 1.0, 1.0, 16.0))
        finally:
            await self._send_to(player, BlockAck(event.packet.sequence))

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
                        self.wake(v)
                        meta = EntityMetadata(v.entity_id, ((13, 8, True),))
                        for viewer in tuple(v.viewers):
                            await self._send_to(viewer, meta)
                    elif v.kind == "tnt_minecart" and item is not None and item.item_id in (self._flint_id, self._fire_charge_id):
                        if v.tnt_fuse < 0:
                            v.tnt_fuse = 80
                            self.wake(v)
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
            if kind.endswith("minecart"):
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
                    state = world.get_block(bx, by, bz)
                    if self._interactions.block(state).name == "water":
                        above = self._boat_body.state(world, bx, by+1, bz, {})
                        surface = by+fluid_height(self._fluids[state], self._fluids[above])
                        await self._place_vehicle(event, slot, kind, (sx, surface, sz))
                        return
                    if self._interactions.full_cube(state):
                        return
            return

        if isinstance(pkt, UseItemOn) and pkt.hand in (0, 1):
            slot = 45 if pkt.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is None or item.item_id not in self._item_map:
                return
            kind, _ = self._item_map[item.item_id]
            world = player.instance
            if not 0 <= pkt.face < 6 or not self.inventory.reachable(player, pkt.location):
                return
            pos = pkt.location
            st = world.get_block(*pos)
            bname = self._interactions.block(st).name
            if kind.endswith("minecart"):
                if bname not in RAIL_NAMES:
                    return
                spos = (pos[0] + 0.5, pos[1] + 0.0625, pos[2] + 0.5)
            else:
                fx = (0, 0, 0, 0, -1, 1)[pkt.face]
                fy = (-1, 1, 0, 0, 0, 0)[pkt.face]
                fz = (0, 0, -1, 1, 0, 0)[pkt.face]
                ax, ay, az = pos[0] + fx, pos[1] + fy, pos[2] + fz
                if not self.inventory.in_view(player, (ax, ay, az)):
                    return
                target = world.get_block(ax, ay, az)
                if target and self._interactions.block(target).name != "water":
                    return
                spos = (ax + 0.5, float(ay), az + 0.5)
            await self._place_vehicle(event, slot, kind, spos, pos)

    def _boat_path_clear(self, boat, pkt):
        world = boat.instance
        if not world.encoder.min_y <= pkt.y < world.encoder.min_y+world.encoder.height:
            return False
        delta = pkt.x-boat.x, pkt.y-boat.y, pkt.z-boat.z
        if not any(delta):
            return True
        # Keep the axis sweeps local even for a long diagonal driver update.
        steps = max(1, math.ceil(2 * max(map(abs, delta))))
        step = tuple(d/steps for d in delta)
        point, cache = boat.position, {}
        for _ in range(steps):
            point, clipped, _, stuck = self._boat_body.clip(world, point, step, cache)
            if stuck or any(abs(a-b) > 1e-7 for a, b in zip(step, clipped)):
                return False
        return True

    def _boat_motion(self, boat, bx, bz):
        world, by = boat.instance, math.floor(boat.y)
        fluids = self._fluids
        value = fluids[world.get_block(bx, by, bz)]
        if 0 < value <= 8:
            above = (fluids[world.get_block(bx, by+1, bz)]
                     if by+1 < world.encoder.min_y+world.encoder.height else 0)
            gap = by+fluid_height(value, above)-boat.y
            if gap >= 0:
                if gap <= .06:
                    boat.vy = 0.
                    return gap
                boat.vy = min(.06, max(0., boat.vy)+.04)
                return boat.vy
        else:
            gap = None
        dy = self._vertical_motion(boat, bx, bz)
        if gap is None and boat.y+dy < by and by > world.encoder.min_y:
            below = fluids[world.get_block(bx, by-1, bz)]
            if 0 < below <= 8:
                gap = by-1+fluid_height(below, value)-boat.y
        if gap is not None and dy <= gap:
            boat.vy = 0.
            return gap
        return dy

    @staticmethod
    def _free_motion(v, body, dy):
        if abs(v.vx) <= 1e-4 and abs(v.vz) <= 1e-4:
            v.vx = v.vz = 0.
            v.y += dy
            return
        position, clipped, _, stuck = body.clip(v.instance, v.position, (v.vx, dy, v.vz), {})
        v.x, v.y, v.z = position
        if stuck or clipped[0] != v.vx:
            v.vx = 0.
        if stuck or clipped[1] != dy:
            v.vy = 0.
        if stuck or clipped[2] != v.vz:
            v.vz = 0.

    def _vertical_motion(self, vehicle, bx, bz):
        """Clip a downward step to the highest supporting face under the center."""
        world = vehicle.instance
        y = vehicle.y
        dy = max(-.8, vehicle.vy-.04)
        vehicle.vy = dy
        if dy > 0:
            return dy
        lx, lz = vehicle.x-bx, vehicle.z-bz
        lowest = max(world.encoder.min_y, math.floor(y+dy)-1)
        for by in range(math.floor(y), lowest-1, -1):
            state = world.get_block(bx, by, bz)
            if not state:
                continue
            if self._interactions.full_cube(state):
                dy = max(dy, by+1-y)
                break
            for left, bottom, near, right, top, far in self._interactions.boxes(state):
                if left <= lx < right and near <= lz < far and by+bottom <= y:
                    dy = max(dy, by+top-y)
        # A support correction is displacement only, never a launch impulse.
        if dy != vehicle.vy:
            vehicle.vy = 0.
        return dy

    # ------------------------------------------------------------------ 20 Hz Boat Buoyancy & Minecart Rail Tick
    async def step(self) -> int:
        if not self._active:
            return 0
        count = 0
        moving = self._awake if self.auto_tick else self._vehicles
        for eid, v in tuple(moving.items()):
            world = v.instance
            if not self._active:
                break
            if not v.alive or self.server.instances.get(world.name) is not world:
                self._suspend(v)
                self._vehicles.pop(eid, None)
                continue
            if v.travelling:
                continue
            if v.y < world.encoder.min_y or v.y >= world.encoder.min_y+world.encoder.height:
                await self.destroy_vehicle(v, drop_item=False)
                continue
            count += 1
            old_x, old_y, old_z = v.position
            old_bx, old_bz = math.floor(v.x), math.floor(v.z)
            old_cx, old_cz = math.floor(v.x)//16, math.floor(v.z)//16
            if v.is_boat:
                # Apply gentle water buoyancy when unmanned
                if not v.passengers:
                    dy = self._boat_motion(v, old_bx, old_bz)
                    self._free_motion(v, self._boat_body, dy)
                    v.vx *= .85
                    v.vz *= .85
                    if v.x != old_x or v.y != old_y or v.z != old_z:
                        v.on_ground = False
                        gateways = getattr(self.server, "_gateway_contacts", None)
                        if gateways is not None and await self._try_gateway(v, gateways):
                            continue
                        crossed = math.floor(v.x)//16 != old_cx or math.floor(v.z)//16 != old_cz
                        await self._publish_motion(v, crossed=crossed)
                    else:
                        self._park(v)
                else:
                    self._suspend(v)
                continue

            # Minecart rail physics
            bx, by, bz = math.floor(v.x), math.floor(v.y), math.floor(v.z)
            st = world.get_block(bx, by, bz)
            blk = self._interactions.block(st)
            if blk.name not in RAIL_NAMES and by - 1 >= world.encoder.min_y:
                below_st = world.get_block(bx, by - 1, bz)
                below_blk = self._interactions.block(below_st)
                if below_blk.name in RAIL_NAMES:
                    by -= 1
                    st, blk = below_st, below_blk
            if blk.name in RAIL_NAMES:
                props = blk.properties(st)
                shape = props.get("shape", "north_south")
                dirs = RAIL_VECTORS.get(shape, ((0, 0, -1), (0, 0, 1)))
                if blk.name == "powered_rail":
                    if props.get("powered"):
                        spd = math.hypot(v.vx, v.vz)
                        if spd < 1e-4:
                            # Boost along rail axis away from solid block if present, else dirs[1]
                            d = dirs[1]
                            neighbor = self._cart_body.state(world, bx+d[0], by+d[1], bz+d[2], {})
                            if any(self._interactions.boxes(neighbor)):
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

                if v.fuel_ticks > 0:
                    spd = math.hypot(v.vx, v.vz)
                    if 0 < spd < .2:
                        v.vx *= .2 / spd
                        v.vz *= .2 / spd
                follow_rail(v, self._cart_body, bx, by, bz, dirs)
            else:
                if v.kind == "tnt_minecart" and math.hypot(v.vx, v.vz) > 0.4 and v.tnt_fuse < 0:
                    v.tnt_fuse = 80
                dy = self._vertical_motion(v, bx, bz)
                v.vx *= 0.85
                v.vz *= 0.85
                self._free_motion(v, self._cart_body, dy)
                v.on_ground = v.vy == 0.0

            # A derailed furnace cart must also finish burning and return to sleep.
            if v.fuel_ticks > 0:
                v.fuel_ticks -= 1
                if v.fuel_ticks == 0 and v.viewers:
                    meta = EntityMetadata(eid, ((13, 8, False),))
                    for viewer in tuple(v.viewers):
                        await self._send_to(viewer, meta)

            gateways = getattr(self.server, "_gateway_contacts", None)
            if gateways is not None and await self._try_gateway(v, gateways):
                continue
            if not v.alive:
                continue

            if v.storage is not None and (old_bx!=math.floor(v.x) or old_bz!=math.floor(v.z)
                                          or math.floor(old_y)!=math.floor(v.y)):
                self._notify_hoppers(v)

            # Hopper minecart item entity suction (blocked on powered activator rail)
            if v.kind == "hopper_minecart" and not (blk.name == "activator_rail" and blk.properties(st).get("powered")):
                if v.hopper_cooldown > 0:
                    v.hopper_cooldown -= 1
                if self.items is not None and self.items._active and v.storage is not None:
                    changed = False
                    for it in tuple(self.items._near(world, v.x, v.y, v.z)):
                        if it.instance is world and math.dist(it.position, (v.x, v.y, v.z)) <= 1.25:
                            stack = it.stack
                            placed = False
                            max_st = max(1, int(self.inventory.data.item_stacks[stack.item_id]))
                            for idx, cur in enumerate(v.storage):
                                if cur is not None and cur.same_item(stack) and cur.count < max_st:
                                    add = min(stack.count, max_st - cur.count)
                                    rem = None if add >= stack.count else stack.with_count(stack.count - add)
                                    if not self.items._automation_take(it, rem):
                                        placed = True
                                        break
                                    v.storage[idx] = cur.with_count(cur.count + add)
                                    changed = True
                                    placed = True
                                    break
                            if not placed:
                                for idx, cur in enumerate(v.storage):
                                    if cur is None:
                                        if not self.items._automation_take(it, None):
                                            break
                                        v.storage[idx] = stack
                                        changed = True
                                        break
                    if changed:
                        self._storage_changed(v)
                        await self.items.refresh(instance=world)
                        if v.container_obj is not None:
                            await self._publish(v.container_obj)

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

            stationary = abs(v.vx)<=1e-4 and abs(v.vy)<=1e-4 and abs(v.vz)<=1e-4
            if stationary and v.tnt_fuse<0 and not v.fuel_ticks:
                self._park(v)
            if not stationary or v.passengers or v.x != old_x or v.y != old_y or v.z != old_z:
                crossed = math.floor(v.x)//16 != old_cx or math.floor(v.z)//16 != old_cz
                for p in tuple(v.passengers):
                    p._handler.x, p._handler.y, p._handler.z = v.x, v.y, v.z
                    if crossed:
                        await p._handler._update_chunks()
                await self._publish_motion(v, crossed=crossed)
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
