"""Bounded world-scoped item frames with atomic inventory and drop edits."""
import asyncio
from itertools import product
import math
import time
import uuid

from ..deadlines import DeadlineQueue
from ..events import (InventoryPacketEvent, PacketReceiveEvent, PlayerAttackEvent, PlayerEntityInteractEvent,
                      PlayerJoinEvent, PlayerLeaveEvent, PlayerSpawnEntityEvent, PlayerViewEvent, PlayerWorldResetEvent)
from ..gamerules import world_game_rule
from ..protocol.packets.entities import EntityMetadata, SpawnEntity
from ..protocol.packets.gameplay import EntityInteract, ItemStack
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from ..world.border import contains_block
from ..world.experience import f32
from ..world.item_frames import frame_data
from ..world.piston_motion import overlaps, translated
from .block_interaction import broadcast_block_sound
from .block_rules import FACES, _Context, offset
from .entity_replication import EntityReplication, _WRITER
from .inventory import prepare_drops, snapshot
from .pick_item import _in_range


class ItemFrame:
    __slots__ = ('entity_id', 'uuid', 'instance', 'cell', 'facing', 'glowing', 'position',
                 '_item', '_rotation', '_revision', 'alive')
    velocity = (0., 0., 0.)
    on_ground = False
    serial = 0
    taken_by = None
    taken_count = 0

    def __init__(self, identity, world, cell, facing, glowing, center, item, rotation):
        self.entity_id, self.uuid = identity, uuid.uuid4()
        self.instance, self.cell, self.facing, self.glowing = world, cell, facing, glowing
        self.position = tuple(value + origin for value, origin in zip(cell, center))
        self._item, self._rotation, self._revision, self.alive = item, rotation, 0, True

    @property
    def x(self):
        return self.position[0]

    @property
    def y(self):
        return self.position[1]

    @property
    def z(self):
        return self.position[2]

    @property
    def item(self):
        return self._item

    @property
    def rotation(self):
        return self._rotation

    @property
    def box(self):
        return frame_data().box(self.cell, self.facing)

    @property
    def payload(self):
        return self._item, self._rotation


class ItemFrameModule(EntityReplication):
    """Install with a player inventory, plus optional item drops."""
    def __init__(self, inventory, *, max_frames=1024, max_visible=128, max_pending=64,
                 auto_tick=True, clock=time.monotonic, write_timeout=.25):
        if any(type(value) is not int or not 1 <= value <= 4096 for value in (max_frames, max_visible, max_pending)):
            raise ValueError('frame limits must be in 1..4096')
        if not math.isfinite(write_timeout) or write_timeout <= 0.:
            raise ValueError('positive frame write timeout required')
        self.inventory = getattr(inventory, 'inventory_owner', inventory)
        self.max_items, self.max_visible, self.max_pending = max_frames, max_visible, max_pending
        self.write_timeout = write_timeout
        self.auto_tick = bool(auto_tick)
        # One retired frame can still occupy the running callback while its replacement is enrolled.
        self.queue = DeadlineQueue(self._check_support, capacity=max_frames + 1, fanout=1, auto=False, clock=clock)
        self._items, self._faces, self._cells, self._viewers, self._pending = {}, {}, {}, {}, set()
        self._falling_drops = {}
        self._watchers = []
        self.server = None
        self._context = None
        self._scene_version = 0
        self._active = False

    def setup(self, context):
        parent = self.inventory._context
        server = context.server
        if (self._context is not None or parent is None or parent._closed or parent.server is not server
                or hasattr(server, '_item_frames')):
            raise ValueError('install the matching player inventory first and use one frame module per server')
        self.data = frame_data()
        self.server, self._context, self._active = server, context, True
        server._item_frames = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_block_commits(self._edits))
        context.add_cleanup(server.observe_instance_removals(self._remove_world))
        context.on(PacketReceiveEvent, self._attack, priority=-52)
        context.on(InventoryPacketEvent, self._interact, priority=-16)
        context.on(PlayerLeaveEvent, self._left)

    def _clear(self):
        self._active = False
        self._watch()
        if getattr(self.server, '_item_frames', None) is self:
            del self.server._item_frames

    @staticmethod
    def _live(player):
        return player.connection.play_joined and not player.connection.closing

    def _world(self, world):
        return (world is not None and self._active and not self._context._closed
                and self.server.instances.get(world.name) is world)

    @property
    def frames(self):
        return tuple(self._items.values())

    def get(self, entity_id):
        return self._items.get(entity_id)

    def _spawn_packet(self, frame, exact, velocity):
        yaw, pitch, head_yaw = self.data.angles[frame.facing]
        kind = self.data.types[frame.glowing][0]
        return SpawnEntity(frame.entity_id, frame.uuid, kind, *frame.cell, yaw, pitch,
                           object_data=frame.facing, head_yaw=head_yaw)

    def _metadata(self, frame, payload):
        stack, rotation = payload
        return EntityMetadata(frame.entity_id, ((self.data.direction_key, self.data.direction_kind, frame.facing),
                                                (self.data.item_key, self.data.item_kind, stack),
                                                (self.data.rotation_key, self.data.rotation_kind, rotation)))

    def _wake(self):
        if self.auto_tick and not self.queue.auto and self.queue.active:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            self.queue.auto = True
            self.queue._ensure_worker()

    def _watch(self):
        if self._active and self._items and not self._watchers:
            for kind in (PlayerJoinEvent, PlayerViewEvent, PlayerWorldResetEvent):
                self._watchers.append(self.server.events.on(kind, self._view))
        elif not self._active or not self._items:
            for remove in self._watchers:
                remove()
            self._watchers.clear()

    async def _view(self, event):
        self._wake()
        await self._refresh_viewer(event.player)

    def _left(self, event):
        self._viewers.pop(event.player, None)

    def _visible(self, player, frame):
        view = self._viewers.get(player)
        tracked = view.seen.get(frame.entity_id) if view is not None else None
        return tracked is not None and tracked.spawned and self._eligible(player, frame)

    def _reach(self, player, inv, frame, distance):
        policy = getattr(self.server, '_player_motion', None)
        state = policy._states.get(player) if policy is not None else None
        pose = state.pose if state is not None else 'crouching' if inv.sneaking else 'standing'
        x, y, z = player.position
        eye = x, y + f32(.4 if pose == 'swimming' else 1.27 if pose == 'crouching' else 1.62), z
        return self._visible(player, frame) and _in_range(eye, frame.box, distance)

    def _mountable(self, context, cell, face):
        world = context.instance
        support = offset(cell, FACES[face ^ 1])
        if not context.inside(cell) or not self.data.supported(context.read(support), face):
            return False
        border = getattr(self.server, '_world_border', None)
        if border is not None:
            bounds = border.bounds(world)
            if not (contains_block(bounds, support) and contains_block(bounds, cell)):
                return False
        box = self.data.box(cell, face)
        cells = product(*(range(value - 1, value + 2) for value in cell))
        return not any(overlaps(box, translated(shape, candidate)) for candidate in cells
                       for shape in self.data.blocks.boxes(context.read(candidate)))

    def _signal(self, world, cell):
        redstone = getattr(self.server, '_redstone', None)
        if redstone is not None:
            redstone.diodes.source_changed(world, cell)

    def analog_at(self, world, cell, face):
        for frame in self._faces.get((world, cell), ()):
            if frame.facing == face:
                return self.data.analog(frame.item, frame.rotation)
        return None

    def _check_values(self, item, rotation):
        if item is not None and (not self.inventory.data.valid_item(item) or item.count != 1):
            raise ValueError('a frame holds exactly one valid item')
        if type(rotation) is not int or not 0 <= rotation < self.data.rotations:
            raise ValueError('invalid item frame rotation')

    def create(self, world, support, facing, *, glowing=False, item=None, rotation=0):
        """Hang a frame on the given support block. Call refresh to publish it."""
        if (not self._world(world) or type(facing) is not int or not 0 <= facing < 6 or type(glowing) is not bool
                or len(support) != 3 or any(type(value) is not int for value in support)):
            raise ValueError('a current instance, block coordinate and valid facing are required')
        self._check_values(item, rotation)
        cell = offset(support, FACES[facing])
        faces = self._faces.get((world, cell), ())
        if any(frame.facing == facing for frame in faces) or not self._mountable(_Context(world), cell, facing):
            raise ValueError('frame has no clear support')
        if len(self._items) + len(self._falling_drops) >= self.max_items:
            raise MemoryError('item frame limit reached')
        identity = self.server.next_entity_id()
        if not 0 < identity <= 0x7fffffff:
            raise OverflowError('entity ID exceeds protocol bounds')
        frame = ItemFrame(identity, world, cell, facing, glowing, self.data.centers[facing], item, rotation)
        self._items[identity] = frame
        self._faces[world, cell] = faces + (frame,)
        self._cells.setdefault(self._spatial(frame), set()).add(identity)
        self._scene_version += 1
        self._watch()
        self._signal(world, cell)
        return frame

    @staticmethod
    def _spatial(frame):
        return frame.instance, *(value // 4 for value in frame.cell)

    async def spawn(self, *args, **options):
        frame = self.create(*args, **options)
        await self.refresh(instance=frame.instance)
        return frame

    def _set(self, frame, item, rotation):
        frame._item, frame._rotation = item, rotation
        frame._revision += 1
        self._scene_version += 1
        self._signal(frame.instance, frame.cell)

    async def set_item(self, frame, item, *, rotation=None):
        if not self._world(frame.instance) or self.get(frame.entity_id) is not frame:
            raise ValueError('current frame required')
        rotation = frame.rotation if rotation is None else rotation
        self._check_values(item, rotation)
        if frame.payload == (item, rotation):
            return False
        self._set(frame, item, rotation)
        await self.refresh(instance=frame.instance)
        return True

    def _retire(self, frame):
        self.queue.discard(frame)
        del self._items[frame.entity_id]
        face_key = frame.instance, frame.cell
        faces = tuple(other for other in self._faces[face_key] if other is not frame)
        if faces:
            self._faces[face_key] = faces
        else:
            del self._faces[face_key]
        key = self._spatial(frame)
        members = self._cells[key]
        members.remove(frame.entity_id)
        if not members:
            del self._cells[key]
        frame.alive = False
        self._scene_version += 1
        self._watch()
        self._signal(frame.instance, frame.cell)

    async def remove(self, frame):
        if self.get(frame.entity_id) is not frame:
            return False
        self._retire(frame)
        await self.refresh(instance=frame.instance)
        return True

    def _remove_world(self, world):
        for frame in tuple(self._items.values()):
            if frame.instance is world:
                self._retire(frame)
        for frame in tuple(self._falling_drops):
            if frame.instance is world:
                del self._falling_drops[frame]
                self.queue.discard(frame)

    def _edits(self, world, cells, reset):
        if not self._items or not self._world(world):
            return
        self._wake()
        if cells is None:
            for frame in self._items.values():
                support = offset(frame.cell, FACES[frame.facing ^ 1])
                if reset is None or any((pos[0] >> 4, pos[2] >> 4) == reset for pos in (frame.cell, support)):
                    self.queue.set(frame, self.queue.clock())
            return
        for x, y, z, _ in cells:
            pos = x, y, z
            for cell in (pos, *(offset(pos, side) for side in FACES)):
                for frame in self._faces.get((world, cell), ()):
                    if frame not in self.queue.pending:
                        self.queue.set(frame, self.queue.clock())

    def _drops(self, frame, remove):
        result = (ItemStack(self.data.types[frame.glowing][1]),) if remove else ()
        return result + ((frame.item,) if frame.item is not None else ())

    def _drop_service(self):
        service = getattr(self.inventory, '_item_service', None)
        return service if service is not None and service._active and service.max_items else None

    async def _check_support(self, frame):
        waiting = self._falling_drops.get(frame)
        if not self._world(frame.instance):
            return
        if waiting is None and (self.get(frame.entity_id) is not frame
                                or self._mountable(_Context(frame.instance), frame.cell, frame.facing)):
            return
        service = self._drop_service()
        batch = None
        remaining = ()
        try:
            if service is not None and world_game_rule(frame.instance, 'entity_drops', True):
                loot = waiting if waiting is not None else self._drops(frame, True)
                # A provider configured for one item can still emit both stacks.
                stacks, remaining = loot[:service.max_items], loot[service.max_items:]
                try:
                    batch = service.reserve(frame.instance, tuple((stack, frame.position, (0., .1, 0.))
                                                                  for stack in stacks))
                except MemoryError:
                    self.queue.set(frame, self.queue.clock() + .25)
                    return
                batch.prepare()
                batch.commit()
            if waiting is None:
                self._retire(frame)
            else:
                del self._falling_drops[frame]
            if remaining:
                self._falling_drops[frame] = remaining
                self.queue.set(frame, self.queue.clock() + .25)
            try:
                if waiting is None:
                    await self.refresh(instance=frame.instance)
                    await self._sound(frame, 'break')
            finally:
                if batch is not None:
                    await batch.publish()
        finally:
            if batch is not None:
                batch.abort()

    async def _sound(self, frame, action):
        kind = 'glow_item_frame' if frame.glowing else 'item_frame'
        point = tuple(value - .5 for value in frame.position)
        await broadcast_block_sound(frame.instance, point, ('minecraft:entity.' + kind + '.' + action, 6, 1., 1., 16.))

    def _start(self, player, inv, modes):
        return (self._world(player.instance) and player.game_mode in modes and player not in self._pending
                and len(self._pending) < self.max_pending and self.inventory.inventories.get(player) is inv
                and inv is not None and self.inventory.menu_token(player) is None
                and self.inventory._active_in(player, player.instance))

    def _token(self, player, inv):
        return (player.instance, player.position, player.movement_epoch, player.game_mode, inv.selected, snapshot(inv))

    def _valid(self, player, inv, expected):
        return (self._world(player.instance) and self.inventory.inventories.get(player) is inv
                and self.inventory._active_in(player, player.instance) and self.inventory.menu_token(player) is None
                and self._token(player, inv) == expected)

    @staticmethod
    def _consume(player, inv, slot, stack):
        if player.game_mode != 1:
            inv.slots[slot] = stack.with_count(stack.count - 1) if stack.count > 1 else None
            inv.bump()

    async def use(self, player, inv, packet, item, slot):
        """Called after ordinary block interactions. Return whether this is a frame item."""
        if item is None or item.item_id not in self.data.items:
            return False
        cell = offset(packet.location, FACES[packet.face])
        if (not self._start(player, inv, (0, 1)) or inv.slots[slot] != item
                or not self.inventory.in_view(player, cell)):
            return True
        glow = self.data.items[item.item_id]
        world, expected = player.instance, self._token(player, inv)
        if not self._mountable(_Context(world), cell, packet.face):
            return True
        kind = 'glow_item_frame' if glow else 'item_frame'
        proposed = player, world, kind, cell, item, packet.hand
        self._pending.add(player)
        try:
            if self.server.events.has(PlayerSpawnEntityEvent):
                request = await self.server.events.emit(PlayerSpawnEntityEvent(*proposed))
                if request.cancelled or request.parent is not None or (
                    request.player, request.instance, request.kind, request.position, request.item, request.hand
                ) != proposed:
                    return True
            if not self._valid(player, inv, expected) or not self.inventory.in_view(player, cell):
                return True
            try:
                frame = self.create(world, packet.location, packet.face, glowing=glow)
            except (ValueError, MemoryError, OverflowError):
                return True
            self._consume(player, inv, slot, item)
            try:
                await self.refresh(instance=world)
                await self._sound(frame, 'place')
            finally:
                await self.inventory.refresh_inventory(player)
            return True
        finally:
            self._pending.discard(player)

    async def _interact(self, event):
        packet = event.packet
        if event.handled or not isinstance(packet, EntityInteract):
            return
        frame = self.get(packet.entity_id)
        if frame is None:
            return
        event.handled = True
        player, inv = event.player, event.inventory
        if (not self._start(player, inv, (0, 1, 2)) or packet.hand not in (0, 1)
                or not all(math.isfinite(value) for value in packet.location)):
            return
        inv.sneaking = packet.sneaking
        if not self._reach(player, inv, frame, 8. if player.game_mode == 1 else 6.):
            return
        slot = 45 if packet.hand else 36 + inv.selected
        item = inv.slots[slot]
        if frame.item is None and item is None:
            return
        expected, revision = self._token(player, inv), frame._revision
        proposed = player, frame, packet.hand, packet.location, packet.sneaking, item
        self._pending.add(player)
        try:
            if self.server.events.has(PlayerEntityInteractEvent):
                request = await self.server.events.emit(PlayerEntityInteractEvent(*proposed))
                if request.cancelled or request.handled or (request.player, request.entity, request.hand,
                    request.location, request.sneaking, request.item) != proposed:
                    return
            if not (self._valid(player, inv, expected) and self._visible(player, frame)
                    and frame._revision == revision and self._mountable(_Context(frame.instance), frame.cell, frame.facing)):
                return
            inserted = frame.item is None
            if inserted:
                self._set(frame, item.with_count(1), frame.rotation)
                self._consume(player, inv, slot, item)
            else:
                self._set(frame, frame.item, (frame.rotation + 1) % self.data.rotations)
            try:
                await self.refresh(instance=frame.instance)
                await self._sound(frame, 'add_item' if inserted else 'rotate_item')
            finally:
                if inserted:
                    await self.inventory.refresh_inventory(player)
        finally:
            self._pending.discard(player)

    async def _attack(self, event):
        if event.cancelled or event.connection.state is not State.PLAY or not isinstance(event.packet, Attack):
            return
        frame = self.get(event.packet.entity_id)
        if frame is None:
            return
        event.cancelled = True
        player = event.connection.play.player
        inv = self.inventory.inventories.get(player)
        if not self._start(player, inv, (0, 1, 2)) or not self._reach(player, inv, frame, 8. if player.game_mode == 1 else 6.):
            return
        self._pending.add(player)
        batch = None
        expected, revision = self._token(player, inv), frame._revision
        destroy = frame.item is None
        try:
            if self.server.events.has(PlayerAttackEvent):
                request = await self.server.events.emit(PlayerAttackEvent(player, frame, 1.))
                if request.cancelled or request.player is not player or request.target is not frame or request.damage <= 0:
                    return
            if (player.game_mode != 1 and world_game_rule(frame.instance, 'entity_drops', True)
                    and self._drop_service() is not None):
                batch = await prepare_drops(player, inv, self._drops(frame, destroy), 'item_frame',
                                            origin=frame.position, velocity=(0., .1, 0.))
                if batch is None:
                    return
            if not (self._valid(player, inv, expected) and frame._revision == revision and self._visible(player, frame)
                    and self._mountable(_Context(frame.instance), frame.cell, frame.facing)):
                return
            if batch is not None:
                if not batch.valid():
                    return
                batch.commit()
            if destroy:
                self._retire(frame)
            else:
                self._set(frame, None, frame.rotation)
            try:
                await self.refresh(instance=frame.instance)
                await self._sound(frame, 'break' if destroy else 'remove_item')
            finally:
                if batch is not None:
                    await batch.publish()
        finally:
            self._pending.discard(player)
            if batch is not None:
                batch.abort()

    def pick(self, player, frame, eye, creative):
        if not self._visible(player, frame) or not _in_range(eye, frame.box, 8. if creative else 6.):
            return None
        return frame.item if frame.item is not None else ItemStack(self.data.types[frame.glowing][1])

    async def tick(self):
        return await self.queue.step()

    async def close(self):
        self._clear()
        await self.queue.close()
        writer = _WRITER.get()
        if writer is not None and writer[0] is self:
            self._viewers.pop(writer[1], None)
            await writer[1].connection.close()
        for frame in tuple(self._items.values()):
            self._retire(frame)
        self._falling_drops.clear()
        await self.refresh()
        self._viewers.clear()
