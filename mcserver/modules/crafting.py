"""Opt-in 2x2/3x3 crafting and recipe book. No tick or idle task."""
import asyncio
from dataclasses import dataclass,field
import math
from weakref import WeakValueDictionary
from ..events import (InventoryPacketEvent,InventoryChangeEvent,InventoryScreenEvent,PlayerJoinEvent,
    PlayerLeaveEvent,PlayerWorldResetEvent,PlayerDeathEvent,PlayerPositionEvent,PlayerViewEvent,BlocksChangedEvent,CraftEvent)
from ..protocol import nbt
from ..protocol.packets.gameplay import (ItemStack,ContainerClick,CloseContainer,SetCreativeSlot,UseItemOn,
    BlockAck,ContainerContent,OpenScreen,CloseScreen)
from ..protocol.packets.crafting import (CraftRecipeRequest,RecipeBookState,RecipeSeen,RecipeBookSettings,
    RecipeBookAdd,CraftRecipeGhost,RecipeProperties)
from ..world.recipes import recipe_data
from ..statistics import award_stat
from .inventory import InventoryClicks,PlayerInventory,copy_inventory,snapshot,prepare_drops
from .recipe_book import recipe_book


@dataclass(slots=True,eq=False)
class _Session:
    player:object
    inventory:object
    window:int
    instance:object
    position:object
    grid:list=field(default_factory=lambda:[None]*9)
    result:object=None
    version:int=0
    state:int=0
    sent:object=None
    drag:int=-1
    drag_slots:int=0
    closed:bool=False


class _OwnedGrid:
    __slots__=('module','session','before','items')
    def __init__(self,module,session):
        self.module,self.session=module,session
        self.before=(session.version,tuple(session.grid),session.result)
        self.items=tuple(item for item in session.grid if item is not None)
    def valid(self):
        s=self.session;m=self.module
        return (not m._context._closed and m._sessions.get(s.player) is s and not s.closed and
                (s.version,tuple(s.grid),s.result)==self.before)
    def commit(self):
        s=self.session;s.grid[:]=(None,)*9;s.result=None;s.version+=1;s.state=(s.state+1)&0x7fffffff


class _TablePlan(InventoryClicks):
    __slots__=('slots','cursor','state','drag','drag_slots')
    def __init__(self,session):
        inv=session.inventory
        self.slots=[session.result,*session.grid,*inv.slots[9:45],inv.slots[45]]
        self.cursor=inv.cursor;self.state=session.state;self.drag=session.drag;self.drag_slots=session.drag_slots
    def slot_range(self):return range(1,46)
    def quick_move_targets(self,slot):
        if slot<10:return range(10,46)
        return range(37,46) if slot<37 else range(10,37)
    def hotbar_slot(self,button):return 46 if button==40 else 37+button
    def bump(self):self.state=(self.state+1)&0x7fffffff


class _PlayerPlan(PlayerInventory):
    __slots__=()
    def __init__(self,inventory):
        for name in PlayerInventory.__slots__:setattr(self,name,getattr(inventory,name))
        self.slots=inventory.slots.copy()
    def quick_move_targets(self,slot):
        return range(9,45) if 1<=slot<=4 else super().quick_move_targets(slot)


def _drops(stacks,data):
    totals={}
    for item in stacks:
        key=(item.item_id,item.components);totals[key]=totals.get(key,0)+item.count
        if len(totals)>128:raise ValueError('craft drop limit')
    result=[]
    for (item,components),count in totals.items():
        while count:
            n=min(count,data.item_stacks[item]);count-=n;result.append(ItemStack(item,n,components))
            if len(result)>128:raise ValueError('craft drop limit')
    return tuple(result)


class CraftingModule:
    def __init__(self,inventory,*,block_access=True,max_screens=1024,write_timeout=.25):
        if type(max_screens) is not int or not 0<=max_screens<=4096:raise ValueError('max_screens must be 0..4096')
        if not math.isfinite(write_timeout) or write_timeout<=0:raise ValueError('invalid write timeout')
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.block_access=bool(block_access)
        self.max_screens,self.write_timeout=max_screens,write_timeout
        self._context=None;self.recipes=None;self.book=None;self._sessions={};self._settings={};self._locks=WeakValueDictionary();self._book_writers={}
        self._watchers=[];self._pending_opens=0;self._sending={}

    def setup(self,context):
        parent=self.inventory._context
        if parent is None or parent._closed or parent.server is not context.server:raise ValueError('install the inventory provider first')
        if getattr(self.inventory,'_crafting_service',None) is not None:raise ValueError('inventory already has crafting')
        self.recipes=recipe_data();self._context=context;self.inventory._crafting_service=self
        context.add_cleanup(self._clear)
        self.book=recipe_book(self.inventory);self.book.add('crafting',self)
        self._settings=self.book.settings;self._book_writers=self.book.writers
        context.add_async_cleanup(self.close)
        context.add_cleanup(self._unwatch)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent,self.on_packet,priority=-60)
        context.on(InventoryScreenEvent,self.on_screen)
        context.on(InventoryChangeEvent,self.on_inventory)
        context.on(PlayerJoinEvent,self.on_join)
        context.on(PlayerLeaveEvent,self.on_leave,priority=-10)
        context.on(PlayerWorldResetEvent,self.on_reset,priority=-50)
        context.on(PlayerDeathEvent,self.on_reset,priority=-50)
        context.add_cleanup(self.inventory.add_owned_source(self._prepare_owned_grid))

    def _prepare_owned_grid(self,player):
        session=self._sessions.get(player)
        return _OwnedGrid(self,session) if session is not None else None

    def _unwatch(self):
        for remove in self._watchers:remove()
        self._watchers.clear()

    def _watch(self):
        if self._sessions and not self._watchers:
            for kind,callback in ((PlayerPositionEvent,self.on_view),(PlayerViewEvent,self.on_view),(BlocksChangedEvent,self.on_blocks)):
                self._watchers.append(self._context.server.events.on(kind,callback))
        elif not self._sessions:self._unwatch()

    def _clear(self):
        if getattr(self.inventory,'_crafting_service',None) is self:del self.inventory._crafting_service
        if self.book is not None:self.book.detach(self)
        self._sessions.clear();self._settings={};self._locks.clear();self._book_writers={};self._sending.clear()

    def _live(self,player):
        return (self._context is not None and not self._context._closed and self.inventory.inventories.get(player) is not None and
            player.game_mode in (0,1,2) and player.can_interact)

    def _lock(self,player):
        lock=self._locks.get(player)
        if lock is None:lock=self._locks[player]=asyncio.Lock()
        return lock

    def _valid_session(self,session):
        p=session.player
        return (not session.closed and self._sessions.get(p) is session and self._live(p) and
            self.inventory.menu_token(p)==(self,session.window) and p.instance is session.instance and
            (session.position is None or (self.inventory.reachable(p,session.position) and
             p.instance.get_block(*session.position)==self.recipes.metadata['station_state'])))

    async def _send(self,player,packet):
        task=asyncio.create_task(player.connection.send(packet));self._sending[player]=task
        try:
            try:await asyncio.wait_for(task,self.write_timeout);return True
            except (ConnectionError,OSError,asyncio.TimeoutError):await player.connection.close();return False
        finally:
            if self._sending.get(player) is task:self._sending.pop(player)

    async def on_join(self,event):
        player=event.player
        if not self._live(player):return
        if self.book.primary(self):await self.book.refresh(player)
        await self.sync(player)

    async def refresh(self):
        for player in tuple(self.inventory.inventories):await self.on_join(PlayerJoinEvent(player))

    def _model(self,player,session):
        return _TablePlan(session) if session is not None else _PlayerPlan(self.inventory.inventories[player])

    @staticmethod
    def _grid(plan,session):return tuple(plan.slots[1:10 if session is not None else 5])

    def _preview(self,plan,session):
        special=getattr(self._context.server,'_special_items',None) if self._context is not None else None
        allocator=special.allocate_zoomed_map if (special is not None and special._active) else None
        match=self.recipes.match(self._grid(plan,session),3 if session is not None else 2,map_zoom_allocator=allocator)
        plan.slots[0]=match.recipe.result if match is not None else None
        return match

    def _source(self,player,session):
        inv=self.inventory.inventories[player]
        return (snapshot(inv),player.instance,player.game_mode,self.inventory.menu_token(player),
            (session.version,tuple(session.grid)) if session is not None else None)

    def _valid(self,player,session,source):
        if not self._live(player):return False
        if session is not None and not self._valid_session(session):return False
        if session is None and self.inventory.menu_token(player) is not None:return False
        return self._source(player,session)==source

    def _commit(self,player,session,plan):
        inv=self.inventory.inventories[player]
        if session is None:
            inv.slots[:]=plan.slots;inv.drag,inv.drag_slots=plan.drag,plan.drag_slots
        else:
            session.grid[:]=plan.slots[1:10];session.result=plan.slots[0];session.version+=1
            session.drag,session.drag_slots=plan.drag,plan.drag_slots
            inv.slots[9:45]=plan.slots[10:46];inv.slots[45]=plan.slots[46]
        inv.cursor=plan.cursor;inv.bump()

    async def sync(self,player,*,force=False):
        inv=self.inventory.inventories.get(player)
        if inv is None:return
        session=self._sessions.get(player);changed=False
        if session is None:
            if self.inventory.menu_token(player) is not None:return
            plan=copy_inventory(inv);self._preview(plan,None)
            if plan.slots[0]!=inv.slots[0]:inv.slots[0]=plan.slots[0];inv.bump();changed=True
            if force or changed:
                async with self._lock(player):await self._send(player,ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
            if changed:await self.inventory._notify_changes(player)
            return
        if not self._valid_session(session):await self.close_player(player);return
        async with self._lock(player):
            if not self._valid_session(session):return
            plan=self._model(player,session);self._preview(plan,session);session.result=plan.slots[0]
            token=(session.version,inv.state,inv.cursor)
            if not force and session.sent==token:return
            session.state=(session.state+1)&0x7fffffff;session.sent=token
            await self._send(player,ContainerContent(session.state,tuple(plan.slots[:46]),inv.cursor,session.window))

    async def open(self,player,position=None):
        if not self._live(player):return False
        if position is not None and (type(position) is not tuple or len(position)!=3 or any(type(v) is not int for v in position)):
            raise ValueError('crafting position must be three integer coordinates')
        reserve=int(player not in self._sessions)
        if reserve and len(self._sessions)+self._pending_opens>=self.max_screens:return False
        if position is not None and (not self.inventory.reachable(player,position) or
            player.instance.get_block(*position)!=self.recipes.metadata['station_state']):return False
        instance=player.instance;self._pending_opens+=reserve
        try:
            await self.inventory.flush_returns(player)
            if self.inventory.pending_items(player):return False
            window=await self.inventory.open_menu(player,self)
            if window is None:return False
            if (not self._live(player) or player.instance is not instance or self.inventory.pending_items(player) or
                (player not in self._sessions and len(self._sessions)>=self.max_screens)):
                self.inventory.release_menu(player,self,window);return False
            inv=self.inventory.inventories[player];session=_Session(player,inv,window,instance,position)
            self._sessions[player]=session;self._watch()
            async with self._lock(player):
                sent=self._valid_session(session) and await self._send(player,OpenScreen(window,self.recipes.metadata['crafting_menu'],nbt.text_component('Crafting')))
            if not sent:
                if self._sessions.get(player) is session:await self.close_player(player,send=False)
                return False
            await self.sync(player,force=True);return self._valid_session(session)
        except BaseException:
            await self.close_player(player,send=False);raise
        finally:self._pending_opens-=reserve

    def _hold_grid(self,player,session=None):
        inv=self.inventory.inventories.get(player)
        if inv is None:return
        grid=session.grid if session is not None else inv.slots[1:5]
        items=tuple(item for item in grid if item is not None)
        if items:self.inventory.hold_returns(player,items)
        if session is not None:session.grid[:]=[None]*9;session.result=None
        else:
            if any(inv.slots[:5]):inv.slots[:5]=[None]*5;inv.bump()

    async def close_player(self,player,*,send=True):
        session=self._sessions.get(player)
        if session is None:return
        self._hold_grid(player,session)
        self._sessions.pop(player,None);session.closed=True;self.inventory.release_menu(player,self,session.window);self._watch()
        await self.inventory.flush_returns(player)
        inv=self.inventory.inventories.get(player)
        if inv is not None:
            if inv.cursor is not None:await self.inventory.return_cursor(player,inv,'inventory_close')
            if send and not player.connection.closing:
                async with self._lock(player):await self._send(player,CloseScreen(session.window))
                await self.inventory.refresh_inventory(player)

    async def on_screen(self,event):
        await self.close_player(event.player)
        self._hold_grid(event.player)
        await self.inventory.flush_returns(event.player)

    async def on_reset(self,event):
        await self.close_player(event.player)
        self._hold_grid(event.player)

    async def on_leave(self,event):
        await self.close_player(event.player,send=False)
        self._hold_grid(event.player);self.book.forget(event.player);self._locks.pop(event.player,None)

    async def on_inventory(self,event):
        if self.inventory.inventories.get(event.player) is event.inventory and self._context is not None and not self._context._closed:
            await self.sync(event.player)

    async def on_view(self,event):
        session=self._sessions.get(event.player)
        if session is not None and not self._valid_session(session):await self.close_player(event.player)

    async def on_blocks(self,event):
        changed={pos for pos,old,new in event.changes}
        for session in tuple(self._sessions.values()):
            if session.instance is event.instance and session.position in changed and not self._valid_session(session):await self.close_player(session.player)

    async def close(self):
        caller=asyncio.current_task();self.book.detach(self)
        async def cleanup(player):
            reentrant=self.book.is_writing(player) or self._book_writers.get(player) is caller or self._sending.get(player) is caller
            await self.close_player(player,send=not reentrant)
            self._hold_grid(player)
            await self.inventory.flush_returns(player)
            if player.connection.closing:return
            if reentrant:await player.connection.close();return
            await self.book.refresh(player)
            await self.inventory.refresh_inventory(player)
        players=tuple(dict.fromkeys((*self._sessions,*self.inventory.inventories)))
        error=None
        for start in range(0,len(players),16):
            results=await asyncio.gather(*(cleanup(player) for player in players[start:start+16]),return_exceptions=True)
            for result in results:
                if isinstance(result,BaseException) and error is None:error=result
        if error is not None:raise error

    async def _apply(self,player,session,plan,source,drops=(),match=None,crafts=0):
        batch=None;inv=self.inventory.inventories[player]
        try:
            if match is not None and self._context.server.events.has(CraftEvent):
                event=CraftEvent(player,match.recipe.index,match.recipe.result,crafts,session.window if session else 0)
                await self._context.server.events.emit(event)
                if event.cancelled or event.result!=match.recipe.result or event.crafts!=crafts:return False
            if not self._valid(player,session,source):return False
            if drops:
                batch=await prepare_drops(player,inv,_drops(drops,self.inventory.data),'crafting_output')
                if batch is None:return False
            if not self._valid(player,session,source) or (batch is not None and not batch.valid()):return False
            if batch is not None:batch.commit()
            self._preview(plan,session);self._commit(player,session,plan)
            if crafts:
                output=match.recipe.result
                award_stat(player,'crafted',output.item_id,crafts*output.count)
            try:
                await self.sync(player,force=True)
                await self.inventory._notify_changes(player)
            finally:
                if batch is not None:await batch.publish()
            return True
        finally:
            if batch is not None:batch.abort()

    def _take(self,plan,session,packet,creative):
        width=3 if session is not None else 2;first=self._preview(plan,session)
        if first is None:return None,0,[]
        result=first.recipe.result;mode,button=packet.mode,packet.button
        if mode==3 and creative and button==2:
            plan.cursor=result.with_count(self.inventory.data.item_stacks[result.item_id]);return None,0,[]
        if mode not in (0,1,2,4) or (mode in (0,4) and button not in (0,1)) or (mode==2 and button not in (*range(9),40)):
            return None,0,[]
        drops=[];crafts=0;limit=64 if mode==1 or (mode==4 and button==1) else 1
        targets=range(10,46) if session is not None else range(9,45)
        for _ in range(limit):
            match=self._preview(plan,session)
            if match is None or match.recipe.index!=first.recipe.index or (match.recipe.index<0 and match.recipe.result!=result):break
            if mode==0:
                cursor=plan.cursor
                if cursor is not None and (not result.same_item(cursor) or cursor.count+result.count>self.inventory.data.item_stacks[result.item_id]):break
                plan.cursor=result.with_count(result.count+(cursor.count if cursor else 0))
            elif mode==1:
                trial=copy_inventory(plan)
                if trial._merge(result,targets,self.inventory.data) is not None:break
                plan.slots[:]=trial.slots
            elif mode==2:
                target=plan.hotbar_slot(button);old=plan.slots[target]
                if old is not None and (not result.same_item(old) or old.count+result.count>plan.capacity(target,result,self.inventory.data)):break
                plan.slots[target]=result.with_count(result.count+(old.count if old else 0))
            else:drops.append(result)
            grid,remainder=self.recipes.consume(self._grid(plan,session),match)
            plan.slots[1:10 if session is not None else 5]=grid
            for item in remainder:
                leftover=plan._merge(item,targets,self.inventory.data)
                if leftover is not None:drops.append(leftover)
            crafts+=1
        return first if crafts else None,crafts,drops

    async def _click(self,player,session,p):
        inv=self.inventory.inventories[player]
        if (session is not None and (p.window!=session.window or p.state!=session.state)) or (session is None and (p.window!=0 or p.state!=inv.state)):
            target=session if session is not None else inv;target.drag=-1;target.drag_slots=0
            await self.sync(player,force=True);return
        if self.inventory.pending_items(player) and 1<=p.slot<=(9 if session else 4):
            await self.sync(player,force=True);return
        source=self._source(player,session);plan=self._model(player,session);drops=[];match=None;crafts=0
        if p.slot==0:match,crafts,drops=self._take(plan,session,p,player.game_mode==1)
        else:
            response=plan.click(p.slot,p.button,p.mode,self.inventory.data,drops=drops,creative=player.game_mode==1)
            if not response:
                if self._valid(player,session,source):
                    target=session if session is not None else inv;target.drag,target.drag_slots=plan.drag,plan.drag_slots
                return
        if not await self._apply(player,session,plan,source,drops,match,crafts):await self.sync(player,force=True)

    def _assignment(self,recipe,counts,quantity):
        tokens=tuple(v for v in recipe.tokens if v)
        units=[item for item,count in counts.items() for _ in range(min(len(tokens),count//quantity)) if self.inventory.data.item_stacks[item]>=quantity]
        edges=[tuple(j for j,item in enumerate(units) if self.recipes.accepts(token,item)) for token in tokens]
        assigned=[-1]*len(units)
        def visit(index,seen):
            for j in edges[index]:
                if j in seen:continue
                seen.add(j)
                if assigned[j]<0 or visit(assigned[j],seen):assigned[j]=index;return True
            return False
        if not all(visit(i,set()) for i in sorted(range(len(tokens)),key=lambda i:len(edges[i]))):return None
        result=[0]*len(tokens)
        for unit,token in enumerate(assigned):
            if token>=0:result[token]=units[unit]
        return tuple(result)

    async def _autofill(self,player,session,p):
        if not 0<=p.recipe<self.recipes.metadata['recipes']:await self.sync(player,force=True);return
        if not self.book._allows(player,p.recipe):
            await self.sync(player,force=True);return
        inv=self.inventory.inventories[player];recipe=self.recipes.recipe(p.recipe);width=3 if session else 2
        if recipe.width>width or recipe.height>width or recipe.count>width*width:
            await self.sync(player,force=True);return
        source=self._source(player,session);plan=self._model(player,session);old_match=self._preview(plan,session)
        targets=range(10,46) if session else range(9,45);grid=self._grid(plan,session)
        for item in grid:
            if item is not None and plan._merge(item,targets,self.inventory.data) is not None:
                await self._ghost(player,session,recipe);return
        counts={}
        for slot in targets:
            item=plan.slots[slot]
            if item is not None and not item.components:counts[item.item_id]=counts.get(item.item_id,0)+item.count
        if p.make_all:
            lo,hi=1,64;quantity=0;assignment=None
            while lo<=hi:
                mid=(lo+hi)//2;choice=self._assignment(recipe,counts,mid)
                if choice is None:hi=mid-1
                else:quantity=mid;assignment=choice;lo=mid+1
        else:
            quantity=1+min((item.count for item in grid if item),default=0) if old_match is not None and old_match.recipe.index==recipe.index else 1
            assignment=self._assignment(recipe,counts,quantity)
        if assignment is None:await self._ghost(player,session,recipe);return
        new_grid=[None]*(width*width)
        cells=[(y+(width-recipe.height)//2)*width+x+(width-recipe.width)//2 for y in range(recipe.height) for x in range(recipe.width) if recipe.tokens[y*recipe.width+x]] if recipe.width else list(range(recipe.count))
        for cell,item_id in zip(cells,assignment):
            need=quantity
            for slot in targets:
                old=plan.slots[slot]
                if old is not None and old.item_id==item_id and not old.components:
                    take=min(need,old.count);need-=take;plan.slots[slot]=old.with_count(old.count-take) if old.count>take else None
                    if not need:break
            if need:raise RuntimeError('invalid recipe assignment')
            new_grid[cell]=ItemStack(item_id,quantity)
        plan.slots[1:10 if session else 5]=new_grid
        if not await self._apply(player,session,plan,source):await self.sync(player,force=True)

    async def _ghost(self,player,session,recipe):
        source=self._source(player,session)
        await self.sync(player,force=True)
        async with self._lock(player):
            if not self.book._allows(player,recipe.index) or not self._valid(player,session,source):return
            await self._send(player,CraftRecipeGhost(session.window if session else 0,self.recipes.displays.get(recipe.index)))

    async def on_packet(self,event):
        if event.handled:return
        player,inv,p=event.player,event.inventory,event.packet
        if self.inventory.inventories.get(player) is not inv:return
        session=self._sessions.get(player);menu=self.inventory.menu_token(player)
        if isinstance(p,(RecipeBookState,RecipeSeen)):
            event.handled=True
            await self.book.packet(player,p)
            return
        if isinstance(p,UseItemOn):
            if (not self.block_access or inv.sneaking or not self._live(player) or
                not self.inventory.in_view(player,p.location) or player.instance.get_block(*p.location)!=self.recipes.metadata['station_state']):return
            event.handled=True
            try:
                if p.sequence>=0 and p.hand in (0,1) and 0<=p.face<6 and not p.border_hit and all(math.isfinite(v) and 0<=v<=1 for v in p.cursor):
                    await self.open(player,p.location)
            finally:
                if p.sequence>=0:await player.connection.send(BlockAck(p.sequence))
            return
        if not isinstance(p,(ContainerClick,CloseContainer,CraftRecipeRequest,SetCreativeSlot)):return
        if menu is not None and menu[0] is not self:return
        if not self._live(player):
            event.handled=True;return
        if session is not None and not self._valid_session(session):
            event.handled=True;await self.close_player(player);return
        if isinstance(p,CloseContainer):
            event.handled=True
            if session is not None:
                if p.window==session.window:await self.close_player(player)
            elif p.window==0:
                self._hold_grid(player);await self.inventory.flush_returns(player)
                await self.inventory.return_cursor(player,inv,'inventory_close');await self.inventory.refresh_inventory(player)
        elif isinstance(p,ContainerClick):
            event.handled=True;await self._click(player,session,p)
        elif isinstance(p,CraftRecipeRequest):
            event.handled=True
            if p.window==(session.window if session else 0):await self._autofill(player,session,p)
            else:await self.sync(player,force=True)
        elif isinstance(p,SetCreativeSlot) and 0<=p.slot<=4:
            event.handled=True
            if session is None and player.game_mode==1 and p.slot>0 and not self.inventory.pending_items(player) and self.inventory.data.valid_item(p.item):
                inv.slots[p.slot]=p.item;inv.bump();await self.sync(player,force=True);await self.inventory._notify_changes(player)
            else:await self.sync(player,force=True)
