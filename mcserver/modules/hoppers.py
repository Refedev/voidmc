"""Optional Java 26.1 hopper menus and bounded, event-driven item transfers."""
import math
import time

from ..deadlines import DeadlineQueue
from ..events import PlayerViewEvent, ServerDistancesChangedEvent
from ..protocol import nbt
from ..protocol.packets.gameplay import BlockAck, UseItemOn
from ..protocol.packets.signs import BlockEntityData
from ..statistics import award_stat
from ..world.chests import is_chest, is_shulker_box
from .block_rules import DIRECTION, FACES, offset
from .containers import Container, ContainerModule
from .processing import Furnace


# The IDs, tray, five slots and cooldown are checked against ExportHoppers.java.
MENU_ID = 16
BLOCK_ENTITY_ID = 18
MOVE_TICKS = 8
SUCTION_BOTTOM = 11 / 16
ITEM_RADIUS = 1 / 8
ITEM_HEIGHT = 1 / 4
EMPTY_SLOTS = (None,) * 5
FURNACES = frozenset(('furnace', 'blast_furnace', 'smoker'))
OTHER_CONTAINERS = frozenset(('dispenser', 'dropper', 'crafter', 'brewing_stand'))
SUCTION_EXCEPTIONS = frozenset(('beehive', 'bee_nest'))
STORAGE_NEIGHBORS = ((0, 0, 0), *FACES)
TICK_SECONDS = .05


class Hopper(Container):
    __slots__ = ('ready_tick', 'retired')

    def __init__(self, owner, anchor):
        super().__init__(owner, 1, 'Hopper', anchor, 'hopper', slots=EMPTY_SLOTS)
        self.ready_tick = 0
        self.retired = False

    def _apply_slots(self, changes):
        changes = tuple(changes)
        if not changes:
            return
        if self._slots is EMPTY_SLOTS:
            self._slots = list(EMPTY_SLOTS)
        super()._apply_slots(changes)
        if not any(self._slots):
            self._slots = EMPTY_SLOTS


class HopperModule(ContainerModule):
    """Five-slot storage, with work driven by block, item and view changes."""

    service_kind = 'hopper'
    packet_priority = -55

    def __init__(self, inventory, *, max_hoppers=512, max_positions=4096,
                 auto_tick=True, clock=time.monotonic):
        super().__init__(inventory, max_containers=max_hoppers)
        self.clock = clock
        self.origin = clock()
        self.queue = DeadlineQueue(self._step, capacity=max_positions, fanout=4,
                                   auto=auto_tick, clock=clock)
        self._chunks = {}
        self._position_count = 0
        self._moving = None
        self.capacity_hits = 0

    def setup(self, context):
        if not self.queue.active:
            raise ValueError('create a new hopper module after closing it')
        super().setup(context)
        server = context.server
        self.inventory._hopper_service = self
        block = self.data.by_name['hopper']
        self._states = dict.fromkeys(range(block.minimum, block.maximum + 1), BLOCK_ENTITY_ID)
        self._radius = min(server.cfg.simulation_distance, server.cfg.view_distance)
        self._bucket = self.inventory.data.item_id('bucket')
        self._water_bucket = self.inventory.data.item_id('water_bucket')
        context.add_cleanup(server.observe_block_commits(self._on_commits, previous=True))
        context.add_cleanup(server.observe_instance_removals(self._remove_world))
        context.add_cleanup(server.provide_block_entities(self, section_data=True))
        context.on(ServerDistancesChangedEvent, self._on_distances, priority=-100)
        context.on(PlayerViewEvent, self._on_view)

    def _clear(self):
        if getattr(self.inventory, '_hopper_service', None) is self:
            del self.inventory._hopper_service
        self._chunks.clear()
        self._position_count = 0
        self._blocks.clear()
        self._containers.clear()
        super()._clear()

    async def close(self):
        self._active = False
        await self.queue.close()
        await super().close()

    def _now(self):
        return max(0, math.floor((self.clock() - self.origin) * 20 + 1e-6))

    def _menu_id(self, container):
        return MENU_ID

    def _menu_title(self, container):
        return nbt.translated_component('container.hopper')

    def _valid(self, player, container):
        return (not container.retired and super()._valid(player, container)
                and self.inventory.in_view(player, container.anchor[1:]))

    def _read(self, world, position):
        x, y, z = position
        if (abs(x) >= 30_000_000 or abs(z) >= 30_000_000 or
                not world.encoder.min_y <= y < world.encoder.min_y + world.encoder.height):
            return 0
        return world.get_block(x, y, z)

    @staticmethod
    def _chunk(anchor):
        world, x, _, z = anchor
        return world, x // 16, z // 16

    def _enroll(self, anchor):
        key = self._chunk(anchor)
        positions = self._chunks.get(key)
        if positions is not None and anchor in positions:
            return True
        if self._position_count == self.queue.capacity:
            self.capacity_hits += 1
            return False
        self._chunks.setdefault(key, set()).add(anchor)
        self._position_count += 1
        return True

    def _forget(self, anchor):
        key = self._chunk(anchor)
        positions = self._chunks.get(key)
        if positions is not None and anchor in positions:
            positions.remove(anchor)
            self._position_count -= 1
            if not positions:
                self._chunks.pop(key)
        self.queue.discard(anchor)

    def create(self, world, position):
        """Return the storage at an existing hopper block, allocating on demand."""
        if not self._active or self.server.instances.get(world.name) is not world:
            raise ValueError('use a current world with an installed hopper module')
        position = tuple(position)
        if self._read(world, position) not in self._states:
            raise ValueError('hopper block is required at this position')
        anchor = world, *position
        hopper = self._storage(anchor, create=True)
        if hopper is None:
            raise MemoryError('hopper capacity reached')
        self._wake(anchor)
        return hopper

    def _storage(self, anchor, *, create=False):
        hopper = self._blocks.get(anchor)
        if hopper is not None or not create:
            return hopper
        if len(self._containers) == self.max_containers:
            now = self._now()
            for empty in self._containers:
                if not empty._viewers and not any(empty._slots) and empty.ready_tick <= now:
                    self.remove(empty)
                    break
        if len(self._containers) == self.max_containers:
            self.capacity_hits += 1
            return None
        if not self._enroll(anchor):
            return None
        hopper = Hopper(self, anchor)
        self._containers.add(hopper)
        self._blocks[anchor] = hopper
        self._refresh_watchers()
        return hopper

    def _retire(self, anchor):
        hopper = self._blocks.pop(anchor, None)
        if hopper is not None:
            hopper.retired = True
            hopper.anchor = None
            if not hopper._viewers and not any(hopper._slots):
                self._containers.discard(hopper)
                self._refresh_watchers()

    def _remove_world(self, world):
        for key, positions in tuple(self._chunks.items()):
            if key[0] is world:
                for anchor in tuple(positions):
                    self._forget(anchor)
                    hopper = self._blocks.pop(anchor, None)
                    if hopper is not None:
                        hopper.retired = True
                        hopper.anchor = None
                        self._containers.discard(hopper)
        self._refresh_watchers()

    def _on_commits(self, world, changes, reset):
        if not self._active:
            return
        if changes is None:
            for key, positions in tuple(self._chunks.items()):
                if key[0] is world and (reset is None or key[1:] == reset):
                    for anchor in tuple(positions):
                        self._retire(anchor)
                        if self._read(world, anchor[1:]) in self._states:
                            self._wake(anchor)
                        else:
                            self._forget(anchor)
                        self.storage_changed(anchor)
            return
        # Release index space before enrolling replacements from the same edit.
        for x, y, z, old, state in changes:
            if old in self._states and state not in self._states:
                anchor = world, x, y, z
                self._forget(anchor)
                self._retire(anchor)
        for x, y, z, old, state in changes:
            anchor = world, x, y, z
            if state in self._states:
                self._enroll(anchor)
            self.storage_changed(anchor)

    def chunk_block_entities(self, world, cx, cz, section_data):
        # Discover generated hoppers while producing their rows. Until a view
        # is acknowledged this only indexes positions and never schedules work.
        discover = self._active and bool(world.players) and self._position_count < self.queue.capacity
        for x, y, z, kind in world.encoder.select_blocks(section_data, self._states):
            position = cx * 16 + x, y, cz * 16 + z
            if discover:
                discover = self._enroll((world, *position))
            yield BlockEntityData(position, kind, b'\0')

    def block_entity_at(self, world, position):
        if world.get_block(*position) in self._states:
            return BlockEntityData(position, BLOCK_ENTITY_ID, b'\0')
        return None

    def _views(self, player, cx, cz):
        if player.game_mode == 3 or not player.connection.play_joined or player.connection.closing:
            return False
        x, _, z = player.position
        return (max(abs(cx - math.floor(x) // 16), abs(cz - math.floor(z) // 16)) <= self._radius
                and player.has_chunk(cx, cz))

    def _viewed(self, anchor):
        world, cx, cz = self._chunk(anchor)
        return any(player.instance is world and self._views(player, cx, cz) for player in world.players)

    def _on_distances(self, event):
        if self._radius == event.active_radius:
            return
        self._radius = event.active_radius
        for (world, cx, cz), anchors in self._chunks.items():
            active = any(p.instance is world and self._views(p, cx, cz) for p in world.players)
            for anchor in anchors:
                if active:
                    self._wake(anchor, viewed=True)
                elif anchor in self.queue.pending:
                    self.queue.discard(anchor)

    def _on_view(self, event):
        player = event.player
        world = player.instance
        if event.confirmed:
            chunks = ((world, cx, cz) for cx, cz in event.confirmed)
        else:
            chunks = (key for key in self._chunks if key[0] is world)
        for key in chunks:
            if (anchors := self._chunks.get(key)) and self._views(player, *key[1:]):
                for anchor in anchors:
                    self._wake(anchor, viewed=True)

    def _wake(self, anchor, *, viewed=False):
        if (not self._active or anchor == self._moving or anchor in self.queue.pending
                or not viewed and not self._viewed(anchor)):
            return
        hopper = self._blocks.get(anchor)
        tick = max(self._now() + 1, hopper.ready_tick if hopper is not None else 0)
        try:
            self.queue.set(anchor, self.origin + tick * TICK_SECONDS)
        except MemoryError:
            self.capacity_hits += 1

    def storage_changed(self, anchor):
        if not self._chunks:
            return
        world, x, y, z = anchor
        for dx, dy, dz in STORAGE_NEIGHBORS:
            neighbor = world, x + dx, y + dy, z + dz
            if neighbor in self._chunks.get(self._chunk(neighbor), ()):
                self._wake(neighbor)

    def item_changed(self, item):
        if not self._chunks or not item.alive or item.picking:
            return
        world, x, y, z = item.instance, item.x, item.y, item.z
        for bx in range(math.floor(x - ITEM_RADIUS), math.ceil(x + ITEM_RADIUS)):
            for bz in range(math.floor(z - ITEM_RADIUS), math.ceil(z + ITEM_RADIUS)):
                if not (positions := self._chunks.get((world, bx // 16, bz // 16))):
                    continue
                for by in range(math.floor(y - 2) + 1, math.ceil(y + ITEM_HEIGHT - SUCTION_BOTTOM)):
                    anchor = world, bx, by, bz
                    if anchor in positions:
                        self._wake(anchor)

    def _container_at(self, world, position, name, *, create=False):
        if name == 'hopper':
            return self._storage((world, *position), create=create)
        if name in FURNACES:
            service = getattr(self.inventory, '_processing_service', None)
            if service is not None and service._active:
                return service._machine_at(world, position, name, create=create)
            return None
        if (name == 'barrel' or is_chest(name) or is_shulker_box(name)) and (service := getattr(self.server, '_chest_containers', None)):
            if not service._active or service.inventory is not self.inventory:
                return None
            positions = ((position,) if (name == 'barrel' or is_shulker_box(name))
                         else service._chest_positions(world, position))
            if positions is not None and (create or any((world, *pos) in service._blocks for pos in positions)):
                return service._anchored_menu(world, positions)
        if name in ('dispenser', 'dropper', 'crafter', 'composter', 'jukebox') and (mech := getattr(self.server, '_mechanisms', None)):
            if mech._active and mech.inventory is self.inventory:
                return mech.hopper_storage(world, position, name, create=create)
        if name in ('decorated_pot', 'chiseled_bookshelf') and (decor := getattr(self.server, '_decor_blocks', None)):
            if decor._active and decor.inventory is self.inventory:
                return decor.hopper_storage(world, position, name, create=create)
        if (veh := getattr(self.server, '_vehicles', None)) is not None:
            storage = veh.hopper_storage(world, position)
            if storage is not None:
                return storage
        return None

    def _insert(self, container, stack, slots):
        """Plan insertion in slot order, preserving the complete item payload."""
        block_name = getattr(container, 'block_name', '')
        if is_shulker_box(block_name) and is_shulker_box(self.inventory.data.item_name(stack.item_id)):
            return [], stack.count
        accepts = getattr(container, 'accepts', None)
        if accepts is not None and not accepts(stack):
            return [], stack.count
        changes, left = [], stack.count
        maximum = getattr(container, 'max_slot_stack', None) or self.inventory.data.item_stacks[stack.item_id]
        for slot in slots:
            existing = container._slots[slot]
            if existing is not None and not existing.same_item(stack):
                continue
            before = existing.count if existing is not None else 0
            count = min(left, maximum - before)
            if count <= 0:
                continue
            changes.append((slot, stack.with_count(before + count)))
            left -= count
            if not left:
                break
        return changes, left

    def _input_slots(self, container, stack, face):
        if hasattr(container, 'input_slots_for_face'):
            return container.input_slots_for_face(face)
        if hasattr(container, 'input_slots'):
            return container.input_slots()
        if not isinstance(container, Furnace):
            return range(len(container._slots))
        if face == 1:
            return (0,)
        if face == 0:
            return ()
        fuel = container._slots[1]
        if (stack.item_id == self._bucket and (fuel is None or fuel.item_id != self._bucket)
                or container.owner.processing.fuel(stack, container.kind)):
            return (1,)
        return ()

    @staticmethod
    def _set_slot(container, slot, item):
        if isinstance(container, Furnace):
            container.owner._automation_set(container, slot, item)
        else:
            container._apply_slots(((slot, item),))

    def _push(self, world, pos, hopper, face, now):
        if hopper is None or hopper._slots is EMPTY_SLOTS:
            return None
        target = offset(pos, FACES[face])
        name = self.data.block(self._read(world, target)).name
        storage = self._container_at(world, target, name, create=True)
        if storage is None or isinstance(storage, Furnace) and not storage.owner._automation_ready(storage):
            return None
        for slot, stack in enumerate(hopper._slots):
            if stack is None:
                continue
            changes, left = self._insert(storage, stack.with_count(1), self._input_slots(storage, stack, face ^ 1))
            if left:
                continue
            if isinstance(storage, Hopper) and storage._slots is EMPTY_SLOTS:
                storage.ready_tick = now + MOVE_TICKS - 1
            target_slot, new_stack = changes[0]
            self._set_slot(storage, target_slot, new_stack)
            self._set_slot(hopper, slot, stack.with_count(stack.count - 1) if stack.count > 1 else None)
            return storage
        return None

    def _pull_container(self, anchor, hopper, source):
        if source is None:
            return None
        furnace = isinstance(source, Furnace)
        if furnace and not source.owner._automation_ready(source):
            return None
        for slot in (2, 1) if furnace else range(len(source._slots)):
            stack = source._slots[slot]
            if stack is None or furnace and slot == 1 and stack.item_id not in (self._bucket, self._water_bucket):
                continue
            if hopper is None:
                hopper = self._storage(anchor, create=True)
                if hopper is None:
                    break
            changes, left = self._insert(hopper, stack.with_count(1), range(len(EMPTY_SLOTS)))
            if not left:
                hopper._apply_slots(changes)
                self._set_slot(source, slot, stack.with_count(stack.count - 1) if stack.count > 1 else None)
                return source
        return None

    def _collect(self, anchor, hopper, *, inside_only):
        items = getattr(self.inventory, '_item_service', None)
        if items is None or not items._active or not items._items:
            return None, False
        world, x, y, z = anchor
        changed = False
        top = y + (1 if inside_only else 2)
        for item in items._near(world, x + .5, y, z + .5):
            if not (item.alive and not item.picking and item.y < top and item.y + ITEM_HEIGHT > y + SUCTION_BOTTOM
                    and x - ITEM_RADIUS < item.x < x + 1 + ITEM_RADIUS
                    and z - ITEM_RADIUS < item.z < z + 1 + ITEM_RADIUS):
                continue
            if hopper is None:
                hopper = self._storage(anchor, create=True)
                if hopper is None:
                    break
            stack = item.stack
            changes, left = self._insert(hopper, stack, range(len(EMPTY_SLOTS)))
            if changes and items._automation_take(item, stack.with_count(left) if left else None):
                hopper._apply_slots(changes)
                changed = True
                if not left:
                    return items, True
        return items if changed else None, False

    async def _step(self, anchor):
        world, x, y, z = anchor
        if not self._active or self.server.instances.get(world.name) is not world or not self._viewed(anchor):
            return
        position = x, y, z
        state = self._read(world, position)
        if state not in self._states:
            self._forget(anchor)
            self._retire(anchor)
            return
        properties = self.data.properties(state)
        enabled = properties['enabled']
        redstone = getattr(self.server, '_redstone', None)
        if redstone is not None and redstone._active:
            powered = redstone.powered_at(world, position)
            if enabled == powered:
                redstone.refresh_at(world, position)
            if powered:
                return
        if not enabled:
            return
        now = self._now()
        hopper = self._blocks.get(anchor)
        if hopper is not None and now < hopper.ready_tick:
            self._wake(anchor, viewed=True)
            return
        self._moving = anchor
        try:
            pushed = self._push(world, position, hopper, DIRECTION[properties['facing']], now)
            pulled, items, absorbed = None, None, False
            if hopper is None or any(slot is None or slot.count < self.inventory.data.item_stacks[slot.item_id]
                                     for slot in hopper._slots):
                above = x, y + 1, z
                top_state = self._read(world, above)
                name = self.data.block(top_state).name
                source = self._container_at(world, above, name)
                pulled = self._pull_container(anchor, hopper, source)
                if pulled is None:
                    hopper = self._blocks.get(anchor)
                    blocks_suction = (source is not None or name == 'hopper' or name == 'barrel' or is_chest(name)
                                      or name in FURNACES or name in OTHER_CONTAINERS or name.endswith('shulker_box')
                                      or name not in SUCTION_EXCEPTIONS and self.data.full_cube(top_state))
                    items, absorbed = self._collect(anchor, hopper, inside_only=blocks_suction)
            hopper = self._blocks.get(anchor)
            moved = pushed is not None or pulled is not None or absorbed
            if moved:
                hopper.ready_tick = now + MOVE_TICKS
        finally:
            self._moving = None
        if moved or items is not None:
            self._wake(anchor, viewed=True)
            for storage in (hopper, pushed, pulled):
                if storage is not None:
                    await storage.owner._publish(storage)
            if items is not None:
                await items.refresh(instance=world)

    async def on_packet(self, event):
        player, packet = event.player, event.packet
        if player in self._sessions:
            await super().on_packet(event)
            return
        if (event.handled or not self._live(player) or not isinstance(packet, UseItemOn)
                or self.inventory.inventories.get(player) is not event.inventory):
            return
        if event.inventory.sneaking and (event.inventory.held is not None or event.inventory.slots[45] is not None):
            return
        if (packet.sequence < 0 or packet.hand not in (0, 1) or not 0 <= packet.face < 6 or packet.border_hit
                or not all(math.isfinite(v) and 0 <= v <= 1 for v in packet.cursor)
                or not self.inventory.reachable(player, packet.location)
                or not self.inventory.in_view(player, packet.location)
                or self._read(player.instance, packet.location) not in self._states):
            return
        event.handled = True
        try:
            if player.can_interact:
                anchor = player.instance, *packet.location
                hopper = self._storage(anchor, create=True)
                if hopper is not None and await self.open(player, hopper):
                    award_stat(player, 'custom', 'inspect_hopper')
        finally:
            await player.connection.send(BlockAck(packet.sequence))

    async def on_blocks(self, event):
        # The synchronous observer already detached the old hopper. A menu
        # cannot resume against a replacement while a click hook is awaiting.
        for session in tuple(self._sessions.values()):
            if session.container.retired:
                await self.close_player(session.player)
        for hopper in tuple(self._containers):
            if hopper.retired and not hopper._viewers and not any(hopper._slots):
                self._containers.discard(hopper)
        self._refresh_watchers()

    async def tick(self):
        """Process a bounded batch for hosts using a manually driven clock."""
        return await self.queue.step()
