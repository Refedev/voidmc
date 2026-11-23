"""Optional, bounded shared containers. No tick, persistence or background queue.

The inventory provider owns player slots. This module owns only menu sessions
and explicitly created/lazily opened containers. All commits are synchronous;
awaited hooks recheck their source snapshots before applying changes.
"""
import asyncio
import json
import math
from pathlib import Path

from ..events import (InventoryPacketEvent, InventoryChangeEvent, BlocksChangedEvent,
    ContainerOpenEvent, ContainerClickEvent, BlockBreakEvent, BlockPlaceEvent, BlockInteractEvent,
    PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent,PlayerWorldResetEvent,PlayerDeathEvent,InventoryScreenEvent)
from ..interaction_data import interaction_data
from ..statistics import award_drops
from ..protocol import nbt
from ..protocol.packets.gameplay import (ItemStack, ContainerClick, CloseContainer,
    ContainerContent, OpenScreen, CloseScreen, UseItemOn, UseItem, PlayerDigging,
    PickBlock, BlockAck)
from .inventory import InventoryClicks,prepare_drops
from .block_interaction import broadcast_changes


class Container:
    __slots__=('rows','title','_slots','_viewers','revision','anchor','block_name','owner')

    def __init__(self,owner,rows,title,anchor=None,block_name=None):
        self.owner,self.rows,self.title=owner,rows,title
        self._slots=[None]*(rows*9)
        self._viewers=set()
        self.revision=0
        self.anchor,self.block_name=anchor,block_name

    @property
    def items(self):return tuple(self._slots)

    @property
    def viewer_count(self):return len(self._viewers)

    def get_item(self,slot):
        if type(slot) is not int or not 0<=slot<len(self._slots):raise ValueError('invalid container slot')
        return self._slots[slot]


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


class ContainerModule:
    """Install with an existing CreativeModule inventory provider.

    Generic 9x1..9x6 menus plus single chest/trapped-chest/barrel access.
    Use await handle.aclose() for removal, including removal of the provider.
    Nonempty block containers reserve their content drops before a gameplay
    break/replacement. Without an item service they remain protected.
    """
    service_kind='container'
    packet_priority=-50

    def __init__(self,inventory,*,max_containers=256,block_access=True):
        if type(max_containers) is not int or not 0<=max_containers<=4096:
            raise ValueError('max_containers must be 0..4096')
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
        context.add_cleanup(lambda:modules.remove(self))
        self.data=interaction_data() if self.block_access else None
        self._menus=json.loads((Path(__file__).parents[1]/'data/containers.json').read_text(encoding='utf-8'))['menus']
        self.server=context.server
        self._active=True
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

    def _refresh_watchers(self):
        # Idle modules should not force the core to allocate movement/edit
        # notifications. Direct registrations are removed, never accumulated in
        # ModuleContext's fixed lifetime subscription list on each open/close.
        desired={}
        if self._active:
            if self._sessions:desired[InventoryChangeEvent]=self.on_inventory
            if any(s.container.anchor is not None for s in self._sessions.values()):
                desired.update({PlayerPositionEvent:self.on_view,PlayerViewEvent:self.on_view})
            if self._blocks:
                desired.update({BlocksChangedEvent:self.on_blocks,BlockBreakEvent:self.protect_break,
                                BlockPlaceEvent:self.protect_place,BlockInteractEvent:self.prepare_block_drops})
        for kind in tuple(self._watchers):
            if kind not in desired:self._watchers.pop(kind)()
        for kind,callback in desired.items():
            if kind not in self._watchers:self._watchers[kind]=self.server.events.on(kind,callback)

    def _clear(self):
        self._active=False
        self._sessions.clear();self._windows.clear()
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
        if container._viewers or any(container._slots):raise ValueError('cannot remove a viewed or nonempty container')
        self._containers.remove(container)
        if container.anchor is not None:self._blocks.pop(container.anchor,None)
        self._refresh_watchers()

    def _owned(self,container):
        if container not in self._containers or container.owner is not self:raise ValueError('container does not belong to this module')

    def _live(self,player):
        return (self._active and player in self.inventory.inventories and
                player.connection.play_joined and not player.connection.closing)

    def _valid(self,player,container):
        if container not in self._containers or not self._live(player) or not player.can_interact:return False
        if container.anchor is None:return True
        if self.data is None:self.data=interaction_data()
        instance,x,y,z=container.anchor
        if player.instance is not instance or not self.inventory.reachable(player,(x,y,z)):return False
        state=instance.get_block(x,y,z);block=self.data.block(state)
        if block.name!=container.block_name:return False
        if block.name in ('chest','trapped_chest'):
            if block.properties(state)['type']!='single':return False
            if y+1<instance.encoder.min_y+instance.encoder.height and self.data.full_cube(instance.get_block(x,y+1,z)):
                return False
        return True

    async def set_item(self,container,slot,item):
        self._owned(container);container.get_item(slot)
        if not self.inventory.data.valid_item(item):raise ValueError('invalid canonical item stack')
        if container._slots[slot]==item:return False
        container._slots[slot]=item;container.revision+=1
        await self._publish(container)
        return True

    async def open(self,player,container):
        self._owned(container)
        if not self._valid(player,container):return False
        previous=self._sessions.get(player);menu=self.inventory.menu_token(player)
        if self.server.events.has(ContainerOpenEvent):
            event=await self.server.events.emit(ContainerOpenEvent(player,container))
            if event.cancelled or not self._valid(player,container):return False
            if self._sessions.get(player) is not previous or self.inventory.menu_token(player)!=menu:return False
        window=await self.inventory.open_menu(player,self)
        if window is None:return False
        if not self._valid(player,container) or self._sessions.get(player) is not None:
            self.inventory.release_menu(player,self,window);return False
        inventory=self.inventory.inventories[player]
        inventory.drag=-1;inventory.drag_slots=0
        self._windows[player]=window
        session=self._make_session(player,inventory,container,window)
        self._sessions[player]=session;container._viewers.add(player)
        self._refresh_watchers()
        try:
            # Serialize the open + initial contents with later peer updates.
            async with session.lock:
                await player.connection.send(OpenScreen(window,self._menu_id(container),nbt.text_component(container.title)))
                if self._sessions.get(player) is session:
                    await self._send_content(session,force=True)
            await self._barrel_state(container)
        except (ConnectionError,asyncio.TimeoutError):
            await player.connection.close();return False
        return self._sessions.get(player) is session

    def _menu_id(self,container):return self._menus[str(container.rows)]
    def _make_session(self,player,inventory,container,window):return _Session(player,inventory,container,window)
    def _make_plan(self,session):return _ClickPlan(session)
    def _click_ready(self,session):return True
    def _click_committed(self,session,changes):pass
    async def _send_properties(self,session,force=False):pass

    async def _send_content(self,session,*,force=False):
        if session.closed or self._sessions.get(session.player) is not session:return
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

    async def close_player(self,player,*,send=True):
        session=self._sessions.pop(player,None)
        if session is None:return
        self.inventory.release_menu(player,self,session.window)
        session.closed=True;session.container._viewers.discard(player)
        self._refresh_watchers()
        inv=session.inventory
        inv.drag=-1;inv.drag_slots=0
        if inv.cursor is not None:
            await self.inventory.return_cursor(player,inv,'container_close')
        if send and not player.connection.closing:
            async with session.lock:
                try:
                    await player.connection.send(CloseScreen(session.window))
                    await player.connection.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
                except (ConnectionError,asyncio.TimeoutError):await player.connection.close()
            await self.inventory._notify_equipment(player)
        await self._barrel_state(session.container)

    async def close(self):
        self._active=False
        self._refresh_watchers()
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

    async def _click(self,session,packet):
        player,container,inv=session.player,session.container,session.inventory
        if not self._valid(player,container):await self.close_player(player);return
        if packet.window!=session.window or packet.state!=session.state:
            session.drag=-1;session.drag_slots=0
            await self._sync(session,force=True);return
        plan=self._make_plan(session)
        before=tuple(plan.slots);cursor=plan.cursor
        source=(container.revision,inv.state,session.state,player.game_mode)
        drops=[]
        response=plan.click(packet.slot,packet.button,packet.mode,self.inventory.data,drops=drops)
        changes=tuple((i,old,new) for i,(old,new) in enumerate(zip(before,plan.slots)) if old!=new)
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
            if not self._valid(player,container):await self.close_player(player);return
            current=self._make_plan(session)
            if source!=(container.revision,inv.state,session.state,player.game_mode) or tuple(current.slots)!=before or current.cursor!=cursor:
                session.drag=-1;session.drag_slots=0
                await self._sync(session,force=True);return
            if not self._click_ready(session) or (batch is not None and not batch.valid()) or (effect is not None and not effect.valid()):
                session.drag=-1;session.drag_slots=0
                await self._sync(session,force=True);return
            if batch is not None:batch.commit()
            if effect is not None:effect.commit()
            size=plan.size
            container_changed=player_changed=False
            for i,old,new in changes:
                if i<size:container._slots[i]=new;container_changed=True
                else:inv.slots[9+i-size if i<size+36 else 45]=new;player_changed=True
            if cursor!=plan.cursor:inv.cursor=plan.cursor;player_changed=True
            session.drag,session.drag_slots=plan.drag,plan.drag_slots
            if container_changed:container.revision+=1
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
        if not self.block_access or not isinstance(p,UseItemOn) or event.inventory.sneaking:return
        if (p.sequence<0 or p.hand not in (0,1) or not 0<=p.face<6 or p.border_hit or
            not all(math.isfinite(v) and 0<=v<=1 for v in p.cursor) or not self.inventory.reachable(player,p.location)):return
        state=player.instance.get_block(*p.location);block=self.data.block(state)
        if block.name not in ('chest','trapped_chest','barrel'):return
        event.handled=True
        if block.name in ('chest','trapped_chest'):
            x,y,z=p.location;instance=player.instance
            if (block.properties(state)['type']!='single' or
                (y+1<instance.encoder.min_y+instance.encoder.height and self.data.full_cube(instance.get_block(x,y+1,z)))):
                await player.connection.send(BlockAck(p.sequence));return
        key=(player.instance,*p.location)
        container=self._blocks.get(key)
        if container is None:
            try:container=self.create(3,'Barrel' if block.name=='barrel' else 'Chest')
            except MemoryError:
                await player.connection.send(BlockAck(p.sequence));return
            container.anchor,container.block_name=key,block.name
            self._blocks[key]=container
            self._refresh_watchers()
        try:await self.open(player,container)
        finally:await player.connection.send(BlockAck(p.sequence))

    async def on_inventory(self,event):
        session=self._sessions.get(event.player)
        if session is not None and event.inventory is session.inventory:await self._sync(session)

    async def on_view(self,event):
        session=self._sessions.get(event.player)
        if session is not None and not self._valid(event.player,session.container):await self.close_player(event.player)

    async def on_leave(self,event):
        await self.close_player(event.player,send=False)
        self._windows.pop(event.player,None)

    def protect_break(self,event):
        container=self._blocks.get((event.player.instance,*event.position))
        if self._active and container is not None and any(container._slots) and getattr(self.inventory,'_item_service',None) is None:
            event.cancelled=True

    def protect_place(self,event):
        container=self._blocks.get((event.player.instance,*event.position))
        if self._active and container is not None and any(container._slots) and self.data.block(event.state).name!=container.block_name and getattr(self.inventory,'_item_service',None) is None:
            event.cancelled=True

    async def prepare_block_drops(self,event):
        if event.cancelled or not self._active:return
        player=event.player
        inv=self.inventory.inventories.get(player)
        if inv is None:return
        for position,old,new in event.changes:
            container=self._blocks.get((player.instance,*position))
            if container is None or self.data.block(new).name==container.block_name or not any(container._slots):continue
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
        for (x,y,z),old,new in event.changes:
            container=self._blocks.get((event.instance,x,y,z))
            if container is None:continue
            if self.data.block(new).name==container.block_name:continue
            for player in tuple(container._viewers):await self.close_player(player)
            if not any(container._slots):self.remove(container)
