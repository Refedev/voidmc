"""Optional, bounded shared and personal containers without a tick loop.

The inventory provider owns player slots. This module owns only menu sessions
and explicitly created/lazily opened containers. All commits are synchronous;
awaited hooks recheck their source snapshots before applying changes.
"""
import asyncio
from itertools import chain
import json
import math
from pathlib import Path
from random import random
from uuid import UUID

from ..events import (InventoryPacketEvent, InventoryChangeEvent, BlocksChangedEvent,
    ContainerOpenEvent, ContainerClickEvent, BlockBreakEvent, BlockPlaceEvent, BlockInteractEvent,
    BlockLootEvent, PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent, PlayerWorldResetEvent,
    PlayerDeathEvent, InventoryScreenEvent)
from ..interaction_data import interaction_data
from ..statistics import award_drops, award_stat
from ..world.chests import (chest_data, chest_entity_kinds, ender_chest_data, is_chest,
                            is_shulker_box, layout as chest_layout, same_storage, shulker_block_ids)
from ..world.redstone import conductor_flags
from ..protocol import nbt
from ..protocol.packets.block_events import BlockAction
from ..protocol.packets.gameplay import (ItemStack, ContainerClick, CloseContainer,
    ContainerContent, OpenScreen, CloseScreen, UseItemOn, UseItem, PlayerDigging,
    PickBlock, BlockAck)
from ..protocol.packets.signs import BlockEntityData
from .inventory import InventoryClicks,prepare_drops
from .block_interaction import broadcast_changes, broadcast_block_sound


_ENDER_CHEST = 'ender_chest'
_EMPTY_ENDER = (None,) * 27
_SHULKER_MENU = 20
_SHULKER_SOUNDS = ('minecraft:block.shulker_box.close', 'minecraft:block.shulker_box.open')
_FACING_OFFSETS = {
    'down': (0, -1, 0), 'up': (0, 1, 0),
    'north': (0, 0, -1), 'south': (0, 0, 1),
    'west': (-1, 0, 0), 'east': (1, 0, 0),
}


class Container:
    __slots__ = ('rows', 'title', '_slots', '_viewers', '_revision', 'anchor', 'block_name', 'owner', '_pair')

    def __init__(self,owner,rows,title,anchor=None,block_name=None,*,slots=None):
        self.owner,self.rows,self.title=owner,rows,title
        self._slots=[None]*(rows*9) if slots is None else slots
        self._viewers=set()
        self._revision=0
        self.anchor,self.block_name=anchor,block_name
        self._pair=None

    @property
    def revision(self):
        return self._revision

    @revision.setter
    def revision(self, value):
        self._revision = value

    @property
    def items(self):return tuple(self._slots)

    @property
    def viewer_count(self):return len(self._viewers)

    def get_item(self,slot):
        if type(slot) is not int or not 0<=slot<len(self._slots):raise ValueError('invalid container slot')
        return self._slots[slot]

    def _apply_slots(self, changes):
        updated = False
        for slot, item in changes:
            self._slots[slot] = item
            updated = True
        if updated:
            self.revision += 1
            if self.anchor is not None:
                self.owner._notify_storage(self.anchor)


class _EnderStorage(Container):
    __slots__ = ('identity', 'opening')

    def __init__(self, owner, identity):
        super().__init__(owner, 3, 'Ender Chest', block_name=_ENDER_CHEST, slots=_EMPTY_ENDER)
        self.identity, self.opening = identity, 0

    def _apply_slots(self, changes):
        changes = tuple(changes)
        if not changes:
            return
        if self._slots is _EMPTY_ENDER:
            self._slots = list(_EMPTY_ENDER)
        super()._apply_slots(changes)
        if not any(self._slots):
            self._slots = _EMPTY_ENDER


def _slot_bytes(item):
    """Charge retained stack payloads even when byte strings are shared."""
    if item is None:
        return 0
    return 4 + (item.item_id.bit_length() - 1) // 7 + sum(1 + len(body) for _, body in item.components)


class _ChestSlots:
    __slots__ = ('first', 'second')

    def __init__(self, first, second):
        self.first, self.second = first._slots, second._slots

    def __len__(self):
        return 54

    def __iter__(self):
        return chain(self.first, self.second)

    def __getitem__(self, slot):
        if slot < 27:
            return self.first[slot]
        return self.second[slot - 27]


class _DoubleChest(Container):
    __slots__ = ('parts',)

    def __init__(self, first, second):
        super().__init__(first.owner, 6, 'Large Chest', first.anchor, first.block_name, slots=_ChestSlots(first, second))
        self.parts = (first, second)

    @property
    def revision(self):
        return self.parts[0].revision + self.parts[1].revision

    def _apply_slots(self, changes):
        first, second = self.parts
        dirty = 0
        for slot, item in changes:
            if slot < 27:
                first._slots[slot] = item
                dirty |= 1
            else:
                second._slots[slot - 27] = item
                dirty |= 2
        if dirty & 1:
            first.revision += 1
            self.owner._notify_storage(first.anchor)
        if dirty & 2:
            second.revision += 1
            self.owner._notify_storage(second.anchor)


class _ClickPlan(InventoryClicks):
    __slots__=('slots','cursor','state','drag','drag_slots','size','creative')

    def __init__(self,session):
        self.size=len(session.container._slots)
        inv=session.inventory
        self.creative=session.player.game_mode==1 if hasattr(session,'player') else inv.creative
        # One hidden offhand entry supports the vanilla F-key swap without
        # inventing an extra wire slot. Never included in drag/quick-move ranges.
        self.slots=[*session.container._slots,*inv.slots[9:45],inv.slots[45]]
        self.cursor=inv.cursor
        self.state=session.state
        self.drag,self.drag_slots=session.drag,session.drag_slots

    def bump(self):self.state=(self.state+1)&0x7fffffff
    def slot_range(self):return range(self.size+36)
    def quick_move_targets(self,slot):
        return range(self.size+35,self.size-1,-1) if slot<self.size else range(self.size)
    def hotbar_slot(self,button):return self.size+36 if button==40 else self.size+27+button


class _Session:
    __slots__=('player','inventory','container','window','state','drag','drag_slots',
               'lock','sent_container','sent_inventory','closed')

    def __init__(self,player,inventory,container,window):
        self.player,self.inventory,self.container=player,inventory,container
        self.window,self.state=window,0
        self.drag,self.drag_slots=-1,0
        self.lock=asyncio.Lock()
        self.sent_container=self.sent_inventory=-1
        self.closed=False


class _EnderSession(_Session):
    __slots__ = ('anchor', 'retired')

    def __init__(self, player, inventory, container, window, anchor):
        super().__init__(player, inventory, container, window)
        self.anchor, self.retired = anchor, False


class _ContainerDrop:
    __slots__=('module','container','before','revision','batch','empty')
    def __init__(self,module,container,batch):
        self.module,self.container,self.batch=module,container,batch
        self.before=container.items;self.revision=container.revision
        self.empty=(None,)*len(self.before)
    def valid(self):
        return (self.module._active and self.container in self.module._containers and
                self.container.revision==self.revision and self.container.items==self.before and self.batch.valid())
    def commit(self):
        self.batch.commit()
        self.container._slots[:]=self.empty;self.container.revision+=1
    def abort(self):self.batch.abort()
    async def publish(self):await self.batch.publish()


class _ShulkerClear:
    __slots__ = ('module', 'container', 'before', 'revision', 'empty')

    def __init__(self, module, container):
        self.module, self.container = module, container
        self.before = container.items
        self.revision = container.revision
        self.empty = (None,) * len(self.before)

    def valid(self):
        return (self.module._active and self.container in self.module._containers
                and self.container.revision == self.revision and self.container.items == self.before)

    def commit(self):
        self.container._slots[:] = self.empty
        self.container.revision += 1

    def abort(self):
        pass

    async def publish(self):
        pass


class _ShulkerPopulate:
    __slots__ = ('module', 'world', 'position', 'block_name', 'items')

    def __init__(self, module, world, position, block_name, items):
        self.module, self.world, self.position = module, world, position
        self.block_name, self.items = block_name, items

    def valid(self):
        return self.module._active

    def commit(self):
        container = self.module._anchored_menu(self.world, (self.position,))
        if container is None:
            return
        names = self.module.inventory.data
        slots = [None] * 27
        for i, item in enumerate(self.items[:27]):
            if item is not None and not is_shulker_box(names.item_name(item.item_id)):
                slots[i] = item
        container._apply_slots((i, item) for i, item in enumerate(slots) if item is not None)

    def abort(self):
        pass

    async def publish(self):
        pass


class ContainerModule:
    """Install with an existing CreativeModule inventory provider.

    Generic 9x1..9x6 menus, chest pairs, single chests, barrels and personal Ender storage.
    Use await handle.aclose() for removal, including removal of the provider.
    Nonempty block containers reserve their content drops before a gameplay
    break/replacement. Without an item service they remain protected.
    """
    service_kind='container'
    packet_priority=-50

    def __init__(self, inventory, *, max_containers=256, block_access=True,
                 max_ender_profiles=256, max_ender_bytes=4 * 1024 * 1024):
        if type(max_containers) is not int or not 0<=max_containers<=4096:
            raise ValueError('max_containers must be 0..4096')
        if type(max_ender_profiles) is not int or not 0 <= max_ender_profiles <= 4096:
            raise ValueError('max_ender_profiles must be 0..4096')
        if type(max_ender_bytes) is not int or not 0 <= max_ender_bytes <= 1 << 30:
            raise ValueError('max_ender_bytes must be 0..1073741824')
        self.inventory=getattr(inventory,'inventory_owner',inventory)
        self.max_containers,self.block_access=max_containers,bool(block_access)
        self._containers=set()
        self._blocks={}
        self._sessions={}
        self._windows={}
        self._active=False
        self.server=None
        self.data=None
        self._menus=None
        self._watchers={}
        self._lid_chunks={}
        self.max_ender_profiles, self.max_ender_bytes = max_ender_profiles, max_ender_bytes
        self._ender_profiles, self._ender_spots = {}, {}
        self._ender_bytes = 0
        self._ender_commit_watch = None
        self._awaiting_shulker_place = set()

    def setup(self,context):
        provider=self.inventory._context
        if self._active or provider is None or provider._closed or provider.server is not context.server:
            raise ValueError('install the inventory provider on this server first')
        if any(isinstance(m,ContainerModule) and m.service_kind==self.service_kind and m._active and m.inventory is self.inventory
               for m in getattr(self.inventory,'_container_modules',())):
            raise ValueError('an inventory provider can have only one container module')
        modules=getattr(self.inventory,'_container_modules',None)
        if modules is None:modules=self.inventory._container_modules=[]
        modules.append(self)
        context.server._container_modules = modules

        def unlink_module():
            modules.remove(self)
            if not modules:
                del context.server._container_modules

        context.add_cleanup(unlink_module)
        self.data=interaction_data() if self.block_access else None
        self._menus=json.loads((Path(__file__).parents[1]/'data/containers.json').read_text(encoding='utf-8'))['menus']
        self.server=context.server
        self._active=True
        if self.block_access and self.service_kind == 'container':
            self.server._chest_containers = self
            context.add_cleanup(lambda: delattr(context.server, '_chest_containers'))
            chest_entity_kinds()
            context.add_cleanup(self.server.provide_block_entities(self, section_data=True))
        context.add_cleanup(self._clear)
        context.add_cleanup(self._stop_watchers)
        context.add_async_cleanup(self.close)
        # The provider cannot be torn down with live dependent screens.
        unlink=provider.add_async_cleanup(context.aclose)
        context.add_cleanup(unlink)
        context.on(InventoryPacketEvent,self.on_packet,priority=self.packet_priority)
        context.on(InventoryScreenEvent,lambda e:self.close_player(e.player))
        context.on(PlayerLeaveEvent,self.on_leave)
        context.on(PlayerDeathEvent,lambda e:self.close_player(e.player))
        context.on(PlayerWorldResetEvent,lambda e:self.close_player(e.player))
        self._refresh_watchers()

    def _stop_watchers(self):
        for remove in tuple(self._watchers.values()):remove()
        self._watchers.clear()
        if self._ender_commit_watch is not None:
            self._ender_commit_watch()
            self._ender_commit_watch = None

    def _refresh_watchers(self):
        # Idle modules should not force the core to allocate movement/edit
        # notifications. Direct registrations are removed, never accumulated in
        # ModuleContext's fixed lifetime subscription list on each open/close.
        desired={}
        if self._active:
            if self._sessions:desired[InventoryChangeEvent]=self.on_inventory
            if self._ender_spots or any(s.container.anchor is not None for s in self._sessions.values()):
                desired.update({PlayerPositionEvent:self.on_view,PlayerViewEvent:self.on_view})
            if self._blocks or self._ender_spots:
                desired[BlocksChangedEvent] = self.on_blocks
            if self._blocks or self._awaiting_shulker_place:
                desired.update({BlockBreakEvent:self.protect_break,
                                BlockPlaceEvent:self.protect_place,
                                BlockInteractEvent:self.prepare_block_drops,
                                BlockLootEvent:self.on_block_loot})
        for kind in tuple(self._watchers):
            if kind not in desired:self._watchers.pop(kind)()
        for kind,callback in desired.items():
            if kind not in self._watchers:self._watchers[kind]=self.server.events.on(kind,callback)
        if self._active and self._ender_spots:
            if self._ender_commit_watch is None:
                self._ender_commit_watch = self.server.observe_block_commits(self._on_ender_commits)
        elif self._ender_commit_watch is not None:
            self._ender_commit_watch()
            self._ender_commit_watch = None

    def _clear(self):
        self._active=False
        self._sessions.clear();self._windows.clear()
        self._lid_chunks.clear()
        self._ender_profiles.clear()
        self._ender_spots.clear()
        self._ender_bytes = 0
        self._awaiting_shulker_place.clear()
        for container in self._containers:
            container._pair = None
        self.server=None

    def create(self,rows=3,title='Container'):
        if not self._active:raise RuntimeError('container module is not installed')
        if type(rows) is not int or not 1<=rows<=6:raise ValueError('rows must be 1..6')
        if not isinstance(title,str) or len(title)>256:raise ValueError('title must be a string of at most 256 characters')
        if len(self._containers)>=self.max_containers:raise MemoryError('container limit reached')
        result=Container(self,rows,title)
        self._containers.add(result)
        return result

    def remove(self,container):
        self._owned(container)
        if container._viewers or any(container._slots) or container._pair is not None and container._pair._viewers:
            raise ValueError('cannot remove a viewed or nonempty container')
        if isinstance(container, _EnderStorage):
            if container.opening:
                raise ValueError('cannot remove a container being opened')
            self._ender_profiles.pop(container.identity)
            return
        if isinstance(container, _DoubleChest):
            self._unlink_pair(container)
            return
        if container._pair is not None:
            self._unlink_pair(container._pair)
        self._containers.remove(container)
        if container.anchor is not None:self._blocks.pop(container.anchor,None)
        self._refresh_watchers()

    def _owned(self,container):
        if not self._owns(container):
            raise ValueError('container does not belong to this module')

    def _notify_storage(self, anchor):
        if anchor is None:
            return
        if (hoppers := getattr(self.inventory, '_hopper_service', None)) is not None:
            hoppers.storage_changed(anchor)
        redstone = getattr(self.server, '_redstone', None)
        if redstone is not None and redstone.diodes.has_comparators:
            world, position = anchor[0], anchor[1:]
            positions = self._chest_positions(world, position) if self.service_kind == 'container' and self.data else None
            for affected in positions or (position,):
                redstone.diodes.source_changed(world, affected)

    def _owns(self, container):
        if isinstance(container, _EnderStorage):
            return self._ender_profiles.get(container.identity) is container
        if isinstance(container, _DoubleChest):
            return container.owner is self and all(part in self._containers and part._pair is container for part in container.parts)
        return container in self._containers and container.owner is self

    @staticmethod
    def _unlink_pair(container):
        for part in container.parts:
            if part._pair is container:
                part._pair = None

    def _live(self,player):
        return (self._active and player in self.inventory.inventories and
                player.connection.play_joined and not player.connection.closing)

    def _valid(self,player,container):
        if not self._owns(container) or not self._live(player) or not player.can_interact:return False
        if isinstance(container, _EnderStorage):
            return False  # Personal storage needs an Ender chest anchor.
        if container.anchor is None:return True
        if self.data is None:self.data=interaction_data()
        instance,x,y,z=container.anchor
        if player.instance is not instance:
            return False
        if is_chest(container.block_name):
            parts = container.parts if isinstance(container, _DoubleChest) else (container,)
            positions = tuple(part.anchor[1:] for part in parts)
            return (any(self.inventory.reachable(player, position) for position in positions)
                    and all(self.inventory.in_view(player, position) for position in positions)
                    and self._layout_matches(instance, positions, parts)
                    and not any(self._obstructed(instance, position) for position in positions))
        if is_shulker_box(container.block_name):
            return (self.inventory.reachable(player, (x, y, z))
                    and self.inventory.in_view(player, (x, y, z))
                    and self.data.block(instance.get_block(x, y, z)).name == container.block_name
                    and not self._shulker_obstructed(instance, (x, y, z), instance.get_block(x, y, z)))
        if not self.inventory.reachable(player,(x,y,z)):return False
        state=instance.get_block(x,y,z);block=self.data.block(state)
        return block.name == container.block_name

    def _shulker_obstructed(self, world, position, state):
        facing = self.data.block(state).properties(state).get('facing', 'up')
        dx, dy, dz = _FACING_OFFSETS.get(facing, (0, 1, 0))
        tx, ty, tz = position[0] + dx, position[1] + dy, position[2] + dz
        if not (world.encoder.min_y <= ty < world.encoder.min_y + world.encoder.height):
            return False
        neighbor = world.get_block(tx, ty, tz)
        return bool(conductor_flags()[neighbor >> 3] & (1 << (neighbor & 7)))

    def _chest_positions(self, world, position):
        state = world.get_block(*position)
        if is_chest(self.data.block(state).name):
            return chest_layout(lambda pos: world.get_block(*pos), position, self.data, state)
        return None

    def chunk_block_entities(self, world, cx, cz, section_data):
        """Attach native rendering records using the actual outgoing block palettes."""
        kinds = chest_entity_kinds()
        for x, y, z, kind in world.encoder.select_blocks(section_data, kinds):
            yield BlockEntityData((cx * 16 + x, y, cz * 16 + z), kind, b'\0')

    def block_entity_at(self, world, position):
        kind = chest_entity_kinds().get(world.get_block(*position))
        return None if kind is None else BlockEntityData(position, kind, b'\0')

    def ender_items(self, identity):
        """Read the retained personal contents of a UUID as an immutable tuple."""
        if not isinstance(identity, UUID):
            raise TypeError('Ender storage identity must be a UUID')
        storage = self._ender_profiles.get(identity)
        return _EMPTY_ENDER if storage is None else storage.items

    def _discard_empty_ender(self, storage):
        if (not storage.opening and not storage._viewers and storage._slots is _EMPTY_ENDER
                and self._ender_profiles.get(storage.identity) is storage):
            self._ender_profiles.pop(storage.identity)
            if not self._ender_profiles:
                self._ender_profiles.clear()

    def _valid_ender(self, player, storage, anchor, *, opening=False):
        world, x, y, z = anchor
        if (not self._owns(storage) or storage.identity != player.uuid or not self._live(player)
                or not player.can_interact or player.instance is not world or player.game_mode == 3):
            return False
        position = x, y, z
        if not self.inventory.in_view(player, position):
            return False
        if self.data.block(world.get_block(*position)).name != _ENDER_CHEST:
            return False
        if opening:
            return self.inventory.reachable(player, position) and not self._obstructed(world, position)
        px, py, pz = player.position
        py += 1.62
        dx = max(x - px, px - x - 1., 0.)
        dy = max(y - py, py - y - 1., 0.)
        dz = max(z - pz, pz - z - 1., 0.)
        reach = 9. if player.game_mode == 1 else 8.5
        return dx * dx + dy * dy + dz * dz < reach * reach

    def _session_valid(self, session):
        if isinstance(session, _EnderSession):
            return not session.retired and self._valid_ender(session.player, session.container, session.anchor)
        return self._valid(session.player, session.container)

    async def _open_ender(self, player, position):
        storage = self._ender_profiles.get(player.uuid)
        if storage is None:
            if len(self._ender_profiles) >= self.max_ender_profiles:
                return
            storage = self._ender_profiles[player.uuid] = _EnderStorage(self, player.uuid)
        storage.opening += 1
        try:
            if await self._open(player, storage, ender_anchor=(player.instance, *position)):
                award_stat(player, 'custom', ender_chest_data()['statistic'])
        finally:
            storage.opening -= 1
            self._discard_empty_ender(storage)

    def _layout_matches(self, world, positions, parts):
        return (self._chest_positions(world, positions[0]) == positions
                and all(same_storage(part.block_name, self.data.block(world.get_block(*pos)).name)
                        for part, pos in zip(parts, positions)))

    @staticmethod
    def _obstructed(world, position):
        x, y, z = position
        if y + 1 >= world.encoder.min_y + world.encoder.height:
            return False
        state = world.get_block(x, y + 1, z)
        return bool(conductor_flags()[state >> 3] & (1 << (state & 7)))

    async def set_item(self,container,slot,item):
        self._owned(container);container.get_item(slot)
        if not self.inventory.data.valid_item(item):raise ValueError('invalid canonical item stack')
        if container._slots[slot]==item:return False
        ender = isinstance(container, _EnderStorage)
        if ender:
            size = self._ender_bytes + _slot_bytes(item) - _slot_bytes(container._slots[slot])
            if size > self.max_ender_bytes:
                raise MemoryError('Ender storage byte limit reached')
        container._apply_slots(((slot, item),))
        if ender:
            self._ender_bytes = size
            self._discard_empty_ender(container)
        await self._publish(container)
        return True

    async def open(self,player,container):
        return await self._open(player, container)

    async def _open(self, player, container, *, ender_anchor=None):
        self._owned(container)
        def valid():
            if ender_anchor is None:
                return self._valid(player, container)
            return self._valid_ender(player, container, ender_anchor, opening=True)

        if not valid():return False
        previous=self._sessions.get(player);menu=self.inventory.menu_token(player)
        if self.server.events.has(ContainerOpenEvent):
            event=await self.server.events.emit(ContainerOpenEvent(player,container))
            if event.cancelled or not valid():return False
            if self._sessions.get(player) is not previous or self.inventory.menu_token(player)!=menu:return False
        window=await self.inventory.open_menu(player,self)
        if window is None:return False
        if not valid() or self._sessions.get(player) is not None:
            self.inventory.release_menu(player,self,window);return False
        inventory=self.inventory.inventories[player]
        inventory.drag=-1;inventory.drag_slots=0
        self._windows[player]=window
        session = (self._make_session(player,inventory,container,window) if ender_anchor is None else
                   _EnderSession(player, inventory, container, window, ender_anchor))
        self._sessions[player]=session;container._viewers.add(player)
        lids = self._change_session_lids(session, opened=True)
        self._refresh_watchers()
        try:
            # Serialize the open + initial contents with later peer updates.
            async with session.lock:
                if isinstance(container, _EnderStorage):
                    title = nbt.translated_component(ender_chest_data()['title'])
                elif isinstance(container, _DoubleChest):
                    title = nbt.translated_component('container.chestDouble')
                else:
                    title = self._menu_title(container)
                await player.connection.send(OpenScreen(window,self._menu_id(container),title))
                if self._sessions.get(player) is session:
                    await self._send_content(session,force=True)
            await self._barrel_state(container)
            await self._publish_lids(lids)
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await player.connection.close();return False
        except BaseException:
            if self._sessions.get(player) is session:
                await self.close_player(player, send=False)
            raise
        return self._sessions.get(player) is session

    def _menu_id(self, container):
        if is_shulker_box(container.block_name):
            return _SHULKER_MENU
        return self._menus[str(container.rows)]

    def _menu_title(self, container):
        if is_shulker_box(container.block_name):
            return nbt.translated_component('container.shulkerBox')
        return nbt.text_component(container.title)
    def _make_session(self,player,inventory,container,window):return _Session(player,inventory,container,window)
    def _make_plan(self,session):return _ClickPlan(session)
    def _click_ready(self,session):return True
    def _click_committed(self,session,changes):pass
    async def _send_properties(self,session,force=False):pass

    async def _send_content(self,session,*,force=False):
        if session.closed or self._sessions.get(session.player) is not session:return
        if isinstance(session, _EnderSession) and session.retired:
            return
        container,inv=session.container,session.inventory
        if not force and (session.sent_container,session.sent_inventory)==(container.revision,inv.state):
            await self._send_properties(session);return
        if (session.sent_container,session.sent_inventory)!=(container.revision,inv.state):
            session.drag=-1;session.drag_slots=0
        session.state=(session.state+1)&0x7fffffff
        revision,inventory_state=container.revision,inv.state
        packet=ContainerContent(session.state,tuple(container._slots)+tuple(inv.slots[9:45]),inv.cursor,session.window)
        await session.player.connection.send(packet)
        # A cancelled write may still be waiting for the connection's writer
        # lock. Keep that snapshot dirty until send succeeds, and record the
        # captured revisions rather than mutations that happened during await.
        session.sent_container,session.sent_inventory=revision,inventory_state
        if not session.closed and self._sessions.get(session.player) is session:await self._send_properties(session,force=True)

    async def _sync(self,session,*,force=False):
        async with session.lock:
            try:await self._send_content(session,force=force)
            except (ConnectionError,asyncio.TimeoutError):await session.player.connection.close()

    async def _publish(self,container,actor=None):
        for player in tuple(container._viewers):
            session=self._sessions.get(player)
            if session is not None and session.container is container:
                await self._sync(session,force=player is actor)
        if container._pair is not None:
            await self._publish(container._pair,actor)

    async def close_player(self,player,*,send=True):
        session=self._sessions.pop(player,None)
        if session is None:return
        self.inventory.release_menu(player,self,session.window)
        session.closed=True;session.container._viewers.discard(player)
        lids = self._change_session_lids(session, opened=False)
        if isinstance(session, _EnderSession):
            self._discard_empty_ender(session.container)
        self._refresh_watchers()
        inv=session.inventory
        inv.drag=-1;inv.drag_slots=0
        try:
            if inv.cursor is not None:
                await self.inventory.return_cursor(player,inv,'container_close')
            if send and not player.connection.closing:
                async with session.lock:
                    try:
                        await player.connection.send(CloseScreen(session.window))
                        await player.connection.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
                    except (ConnectionError,OSError,asyncio.TimeoutError):await player.connection.close()
                await self.inventory._notify_equipment(player)
        finally:
            await self._barrel_state(session.container)
            await self._publish_lids(lids)

    async def close(self):
        self._active=False
        self._refresh_watchers()
        redstone = getattr(self.server, '_redstone', None)
        if redstone is not None and redstone.diodes.has_comparators:
            for anchor in self._blocks:
                self._notify_storage(anchor)
        for player in tuple(self._sessions):await self.close_player(player)

    async def _barrel_state(self,container):
        if container.block_name!='barrel' or container.anchor is None:return
        instance,x,y,z=container.anchor
        state=instance.get_block(x,y,z);block=self.data.block(state)
        if block.name!='barrel':return
        changed=block.state(state,open=bool(container._viewers))
        if changed==state:return
        try:instance.set_block(x,y,z,changed)
        except (ValueError,MemoryError):return
        # Reuse confirmed-view block broadcasts without requiring a player owner.
        await broadcast_changes(instance,{(x,y,z):changed},previous={(x,y,z):state})

    def _change_lids(self, container):
        if container.anchor is None or not (is_chest(container.block_name) or is_shulker_box(container.block_name)):
            return None
        world = container.anchor[0]
        parts = container.parts if isinstance(container, _DoubleChest) else (container,)
        changed = []
        sound = None
        for part in parts:
            pos = part.anchor[1:]
            count = sum(viewer.game_mode != 3 for viewer in part._viewers)
            if part._pair is not None:
                count += sum(viewer.game_mode != 3 for viewer in part._pair._viewers)
            before = self._set_lid_count(world, pos, part.block_name, count)
            if before is None:
                continue
            changed.append(pos)
            if part is parts[0] and bool(before) != bool(count):
                sound = bool(count)
        if changed:
            other = parts[1].anchor[1:] if len(parts) == 2 else None
            return world, changed, parts[0].anchor[1:], other, parts[0].block_name, sound
        return None

    def _set_lid_count(self, world, pos, name, count):
        key = world, pos[0] // 16, pos[2] // 16
        entries = self._lid_chunks.get(key)
        before = entries.get(pos, 0) if entries is not None else 0
        if count == before:
            return None
        if count:
            if entries is None:
                entries = self._lid_chunks[key] = {}
            entries[pos] = count
        else:
            entries.pop(pos)
            if not entries:
                del self._lid_chunks[key]
        if name == 'trapped_chest':
            redstone = getattr(self.server, '_redstone', None)
            if redstone is not None:
                redstone.chest_signal_changed(world, pos, before, count)
        return before

    def _change_session_lids(self, session, *, opened):
        if not isinstance(session, _EnderSession):
            return self._change_lids(session.container)
        anchor = session.anchor
        sessions = self._ender_spots.get(anchor)
        if opened:
            if sessions is None:
                sessions = self._ender_spots[anchor] = set()
            sessions.add(session)
        elif sessions is not None:
            sessions.discard(session)
            if not sessions:
                del self._ender_spots[anchor]
                if not self._ender_spots:
                    self._ender_spots.clear()
        if session.retired:
            return None
        world, pos = anchor[0], anchor[1:]
        count = sum(not active.retired and active.player.game_mode != 3 for active in sessions or ())
        before = self._set_lid_count(world, pos, _ENDER_CHEST, count)
        if before is None:
            return None
        sound = bool(count) if bool(before) != bool(count) else None
        return world, (pos,), pos, None, _ENDER_CHEST, sound

    def _on_ender_commits(self, world, changes, reset):
        if changes is None:
            anchors = (anchor for anchor in self._ender_spots
                       if anchor[0] is world and (reset is None or (anchor[1] // 16, anchor[3] // 16) == reset))
        else:
            block = self.data.by_name[_ENDER_CHEST]
            anchors = ((world, x, y, z) for x, y, z, state in changes if not block.minimum <= state <= block.maximum)
        for anchor in anchors:
            sessions = self._ender_spots.get(anchor)
            if sessions and any(not session.retired for session in sessions):
                for session in sessions:
                    session.retired = True
                self._set_lid_count(world, anchor[1:], _ENDER_CHEST, 0)

    def _lid_count(self, world, pos):
        entries = self._lid_chunks.get((world, pos[0] // 16, pos[2] // 16))
        return 0 if entries is None else entries.get(pos, 0)

    async def _send_lid(self, player, world, pos, *, open_only=False):
        c = player.connection
        cx, cz = pos[0] // 16, pos[2] // 16
        if player.instance is not world or not player.has_chunk(cx, cz) or c.closing:
            return
        native = chest_data()

        def current():
            if player.instance is not world or not c.play_joined or not player.has_chunk(cx, cz):
                return None
            block = self.data.block(world.get_block(*pos))
            traits = native['blocks'].get(block.name)
            count = self._lid_count(world, pos)
            if not count and open_only:
                return None
            if block.name == _ENDER_CHEST:
                ender = ender_chest_data()
                return BlockAction(pos, ender['lid_event'], min(count, 255), ender['ender_block_id'])
            if is_shulker_box(block.name):
                shulker_id = shulker_block_ids().get(block.name)
                if shulker_id is not None:
                    return BlockAction(pos, native['block_event'], min(count, 255), shulker_id)
                return None
            if traits is not None:
                return BlockAction(pos, native['block_event'], min(count, 255), traits['id'])
            return None

        try:
            async with asyncio.timeout(.25):
                await c._send_current(current)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await c.close()

    async def _publish_lids(self, event):
        if event is None:
            return
        world, positions, first, other, kind, sound = event
        for player in tuple(world.players):
            for pos in positions:
                await self._send_lid(player, world, pos)
        if sound is None or sound != bool(self._lid_count(world, first)):
            return
        block = self.data.block(world.get_block(*first))
        if not same_storage(kind, block.name):
            return
        sounds = (ender_chest_data()['sounds'] if kind == _ENDER_CHEST
                  else _SHULKER_SOUNDS if is_shulker_box(kind)
                  else chest_data()['blocks'][block.name]['sounds'])
        name = sounds[int(sound)]
        center = first
        if other is not None:
            center = tuple((a + b) * .5 for a, b in zip(first, other))
        await broadcast_block_sound(world, center, (name, 4, .5, .9 + random() * .1, 16.))

    def _anchored_menu(self, world, positions):
        anchors = tuple((world, *pos) for pos in positions)
        names = tuple(self.data.block(world.get_block(*pos)).name for pos in positions)
        existing = tuple(self._blocks.get(anchor) for anchor in anchors)
        if (len(self._containers) + existing.count(None) > self.max_containers
                or any(container is not None and not same_storage(container.block_name, name)
                       for container, name in zip(existing, names))):
            return None
        parts = []
        for container, anchor, name in zip(existing, anchors, names):
            if container is None:
                title = ('Barrel' if name == 'barrel'
                         else 'Shulker Box' if is_shulker_box(name)
                         else 'Chest')
                container = self.create(3, title)
                container.anchor, container.block_name = anchor, name
                self._blocks[anchor] = container
            parts.append(container)
        self._refresh_watchers()
        if len(parts) == 1:
            return parts[0]
        first, second = parts
        if first._pair is second._pair and first._pair is not None and first._pair.parts == (first, second):
            return first._pair
        for part in parts:
            if part._pair is not None:
                self._unlink_pair(part._pair)
        first._pair = second._pair = _DoubleChest(first, second)
        return first._pair

    async def _click(self,session,packet):
        player,container,inv=session.player,session.container,session.inventory
        if not self._session_valid(session):await self.close_player(player);return
        if packet.window!=session.window or packet.state!=session.state:
            session.drag=-1;session.drag_slots=0
            await self._sync(session,force=True);return
        plan=self._make_plan(session)
        before=tuple(plan.slots);cursor=plan.cursor
        source=(container.revision,inv.state,session.state,player.game_mode)
        drops=[]
        response=plan.click(packet.slot,packet.button,packet.mode,self.inventory.data,drops=drops)
        changes=tuple((i,old,new) for i,(old,new) in enumerate(zip(before,plan.slots)) if old!=new)
        size = plan.size
        if is_shulker_box(container.block_name):
            names = self.inventory.data
            if any(new is not None and is_shulker_box(names.item_name(new.item_id)) for i, _, new in changes if i < size):
                session.drag = -1
                session.drag_slots = 0
                await self._sync(session, force=True)
                return
        if self.server.events.has(ContainerClickEvent):
            event=await self.server.events.emit(ContainerClickEvent(player,container,packet.slot,packet.button,packet.mode,changes,cursor,plan.cursor))
            if event.cancelled:
                session.drag=-1;session.drag_slots=0
                await self._sync(session,force=True);return
        batch=None
        if drops:
            batch=await prepare_drops(player,inv,drops,'container_throw')
            if batch is None:
                session.drag=-1;session.drag_slots=0
                await self._sync(session,force=True);return
        effect=None
        try:
            prepare=getattr(self,'_prepare_click',None)
            if prepare is not None:
                effect=await prepare(session,changes)
                if effect is False:
                    effect=None;await self._sync(session,force=True);return
            if self._sessions.get(player) is not session:return
            if not self._session_valid(session):await self.close_player(player);return
            current=self._make_plan(session)
            if source!=(container.revision,inv.state,session.state,player.game_mode) or tuple(current.slots)!=before or current.cursor!=cursor:
                session.drag=-1;session.drag_slots=0
                await self._sync(session,force=True);return
            if not self._click_ready(session) or (batch is not None and not batch.valid()) or (effect is not None and not effect.valid()):
                session.drag=-1;session.drag_slots=0
                await self._sync(session,force=True);return
            size=plan.size
            ender = isinstance(container, _EnderStorage)
            if ender:
                projected = self._ender_bytes + sum(_slot_bytes(new) - _slot_bytes(old)
                                                     for i, old, new in changes if i < size)
                if projected > self.max_ender_bytes:
                    session.drag = -1
                    session.drag_slots = 0
                    await self._sync(session, force=True)
                    return
            if batch is not None:batch.commit()
            if effect is not None:effect.commit()
            player_changed=False
            container._apply_slots((i, new) for i, _, new in changes if i < size)
            if ender:
                self._ender_bytes = projected
            for i,old,new in changes:
                if i >= size:
                    inv.slots[9+i-size if i<size+36 else 45]=new
                    player_changed=True
            if cursor!=plan.cursor:inv.cursor=plan.cursor;player_changed=True
            session.drag,session.drag_slots=plan.drag,plan.drag_slots
            if player_changed:inv.bump()
            if batch is not None:award_drops(player,drops)
            self._click_committed(session,changes)
            try:
                if response:await self._publish(container,actor=player)
            finally:
                if effect is not None:await effect.publish()
                if batch is not None:await batch.publish()

        finally:
            if effect is not None:effect.abort()
            if batch is not None:batch.abort()

    async def on_packet(self,event):
        if event.handled or not self._live(event.player) or self.inventory.inventories.get(event.player) is not event.inventory:return
        player,p=event.player,event.packet
        session=self._sessions.get(player)
        if isinstance(p,CloseContainer):
            if session is not None:
                event.handled=True
                if p.window==session.window:await self.close_player(player)
            elif p.window!=0:event.handled=True
            return
        if isinstance(p,ContainerClick):
            if session is not None:event.handled=True;await self._click(session,p)
            elif p.window!=0:event.handled=True
            return
        if session is not None and isinstance(p,(UseItemOn,UseItem,PlayerDigging,PickBlock)):
            event.handled=True
            if hasattr(p,'sequence') and p.sequence>=0:await player.connection.send(BlockAck(p.sequence))
            return
        if not self.block_access or not isinstance(p,UseItemOn):return
        inv = event.inventory
        if any(it is not None and it.container_items and is_shulker_box(self.inventory.data.item_name(it.item_id))
               for it in (inv.slots[36 + inv.selected], inv.slots[45])):
            self._awaiting_shulker_place.add(player)
            self._refresh_watchers()
        if inv.sneaking and (inv.held is not None or inv.slots[45] is not None):
            return
        if (p.sequence<0 or p.hand not in (0,1) or not 0<=p.face<6 or p.border_hit or
            not all(math.isfinite(v) and 0<=v<=1 for v in p.cursor) or not self.inventory.reachable(player,p.location)):return
        world = player.instance
        state = world.get_block(*p.location)
        block = self.data.block(state)
        chest = is_chest(block.name)
        shulker = is_shulker_box(block.name)
        ender = block.name == _ENDER_CHEST
        if not chest and not shulker and not ender and block.name != 'barrel':
            return
        event.handled=True
        try:
            if not player.can_interact:
                return
            if ender:
                await self._open_ender(player, p.location)
                return
            positions = self._chest_positions(world, p.location) if chest else (p.location,)
            if positions is None or not all(self.inventory.in_view(player, pos) for pos in positions):
                return
            if chest and any(self._obstructed(world, pos) for pos in positions):
                return
            if shulker and self._shulker_obstructed(world, p.location, state):
                return
            container = self._anchored_menu(world, positions)
            if container is not None:
                await self.open(player, container)
        finally:
            await player.connection.send(BlockAck(p.sequence))

    async def on_inventory(self,event):
        session=self._sessions.get(event.player)
        if session is not None and event.inventory is session.inventory:await self._sync(session)

    async def on_view(self,event):
        session=self._sessions.get(event.player)
        if session is not None and not self._session_valid(session):await self.close_player(event.player)
        if isinstance(event, PlayerViewEvent):
            world = event.player.instance
            for cx, cz in event.confirmed:
                entries = self._lid_chunks.get((world, cx, cz))
                if entries:
                    for pos in tuple(entries):
                        await self._send_lid(event.player, world, pos, open_only=True)

    async def on_leave(self,event):
        self._awaiting_shulker_place.discard(event.player)
        await self.close_player(event.player,send=False)
        self._windows.pop(event.player,None)

    def protect_break(self,event):
        container=self._blocks.get((event.player.instance,*event.position))
        if self._active and container is not None and any(container._slots) and getattr(self.inventory,'_item_service',None) is None:
            event.cancelled=True

    def protect_place(self,event):
        container=self._blocks.get((event.player.instance,*event.position))
        if self._active and container is not None and any(container._slots) and not same_storage(container.block_name, self.data.block(event.state).name) and getattr(self.inventory,'_item_service',None) is None:
            event.cancelled=True

    async def on_block_loot(self, event):
        if event.cancelled or not self._active:
            return
        block = self.data.block(event.state)
        if not is_shulker_box(block.name):
            return
        container = self._blocks.get((event.player.instance, *event.position))
        if container is None or not any(container._slots):
            return
        item_id = self.inventory.data.item_id(block.name)
        stacks = []
        updated = False
        for stack in event.stacks:
            if not updated and stack.item_id == item_id:
                stacks.append(stack.with_container_items(tuple(container._slots)))
                updated = True
            else:
                stacks.append(stack)
        if not updated:
            stacks.append(ItemStack(item_id, 1).with_container_items(tuple(container._slots)))
        event.stacks = tuple(stacks)

    async def prepare_block_drops(self,event):
        if event.cancelled or not self._active:return
        player=event.player
        if player in self._awaiting_shulker_place:
            self._awaiting_shulker_place.discard(player)
            self._refresh_watchers()
        inv=self.inventory.inventories.get(player)
        if inv is None:return
        for position,old,new in event.changes:
            new_name = self.data.block(new).name
            if event.action == 'place' and is_shulker_box(new_name):
                held = inv.slots[36 + inv.selected]
                off = inv.slots[45]
                chosen = None
                for candidate in (held, off):
                    if candidate is None:
                        continue
                    placed_state = self.inventory.data.block_for_item(candidate.item_id)
                    if placed_state is not None and self.data.block(placed_state).name == new_name:
                        chosen = candidate
                        break
                if chosen is not None and chosen.container_items:
                    event.add_effect(_ShulkerPopulate(self, player.instance, position, new_name, chosen.container_items))
            container=self._blocks.get((player.instance,*position))
            if container is None or same_storage(container.block_name, new_name) or not any(container._slots):continue
            if is_shulker_box(container.block_name) and event.action == 'break':
                if player.game_mode == 0:
                    event.add_effect(_ShulkerClear(self, container))
                    continue
                if player.game_mode == 1:
                    before, revision = container.items, container.revision
                    x, y, z = position
                    box_item = ItemStack(self.inventory.data.item_id(container.block_name), 1).with_container_items(before)
                    batch = await prepare_drops(player, inv, (box_item,), 'container_break',
                                                origin=(x+.5, y+.5, z+.5), velocity=(0., .1, 0.))
                    if batch is None:
                        event.cancelled = True; return
                    if not self._active or container.items != before or container.revision != revision:
                        batch.abort(); event.cancelled = True; return
                    try:
                        event.add_effect(_ContainerDrop(self, container, batch))
                    except BaseException:
                        batch.abort(); raise
                    continue
            before,revision=container.items,container.revision
            x,y,z=position
            batch=await prepare_drops(player,inv,tuple(s for s in before if s),'container_break',
                                      origin=(x+.5,y+.5,z+.5),velocity=(0.,.1,0.))
            if batch is None:
                event.cancelled=True;return
            if not self._active or container.items!=before or container.revision!=revision:
                batch.abort();event.cancelled=True;return
            try:event.add_effect(_ContainerDrop(self,container,batch))
            except BaseException:batch.abort();raise

    async def on_blocks(self,event):
        world = event.instance
        if self._ender_spots:
            for pos, _, _ in event.changes:
                for session in tuple(self._ender_spots.get((world, *pos), ())):
                    if self._sessions.get(session.player) is session and not self._session_valid(session):
                        await self.close_player(session.player)
        affected = {container for pos, _, _ in event.changes if (container := self._blocks.get((world, *pos))) is not None}
        for part in affected:
            pair = part._pair
            if pair is not None:
                positions = tuple(member.anchor[1:] for member in pair.parts)
                if not self._layout_matches(world, positions, pair.parts):
                    for player in tuple(pair._viewers):
                        if self._sessions.get(player) is not None and self._sessions[player].container is pair:
                            await self.close_player(player)
                    self._unlink_pair(pair)
            for player in tuple(part._viewers):
                if not self._valid(player, part):
                    await self.close_player(player)
            block = self.data.block(world.get_block(*part.anchor[1:]))
            if same_storage(part.block_name, block.name):
                part.block_name = block.name
            elif self._owns(part) and not any(part._slots) and not part._viewers:
                self.remove(part)
