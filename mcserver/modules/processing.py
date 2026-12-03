"""Optional shared furnace/blast/smoker machines with event-driven deadlines."""
import asyncio
from contextvars import ContextVar
import math
import time

from ..deadlines import DeadlineQueue
from ..events import (InventoryPacketEvent,PlayerJoinEvent,BlocksChangedEvent,FurnaceBurnEvent,FurnaceSmeltEvent,FurnaceCookedEvent)
from ..protocol.packets.gameplay import (UseItemOn,ContainerClick,CloseContainer,UseItem,PlayerDigging,PickBlock,BlockAck)
from ..protocol.packets.processing import WindowProperty
from ..protocol.packets.crafting import CraftRecipeRequest,RecipeBookState,RecipeSeen
from ..world.processing import processing_data
from ..world.cooking import CookingState,can_cook,quiet_span,step
from ..statistics import award_stat
from .containers import Container,ContainerModule,_Session,_ClickPlan
from .block_interaction import broadcast_changes
from .recipe_book import recipe_book

_WRITING=ContextVar('processing_screen_writer',default=None)


class Furnace(Container):
    __slots__=('kind','state','lease','generation','busy','used_recipes','paused','retired','lit_pending','implicit',
               'automation_waiting')
    def __init__(self,owner,kind,title,tick,lease):
        super().__init__(owner,1,title);self._slots=[None]*3
        self.kind=kind;self.state=CookingState(self._slots,tick=tick);self.lease=lease
        self.generation=0;self.busy=False;self.used_recipes={};self.paused=self.retired=self.lit_pending=self.implicit=False
        self.automation_waiting=False


class _FurnaceSession(_Session):
    __slots__=('properties',)
    def __init__(self,*args):super().__init__(*args);self.properties=None


class _FurnacePlan(_ClickPlan):
    __slots__=('data','kind')
    def __init__(self,session):
        super().__init__(session);self.data=session.container.owner.processing;self.kind=session.container.kind
    def capacity(self,slot,item,data):
        if slot==2:return 0
        if slot==1:
            if item.item_id==self.data.metadata['bucket']:return 1
            if not self.data.fuel(item,self.kind):return 0
        return super().capacity(slot,item,data)
    def quick_move_targets(self,slot):
        if slot==2:return range(38,2,-1)
        if slot<3:return range(3,39)
        item=self.slots[slot]
        if self.data.find(self.kind,item) is not None:return (0,)
        if self.data.fuel(item,self.kind):return (1,)
        return range(30,39) if slot<30 else range(3,30)


class ProcessingModule(ContainerModule):
    """A machine has 3 slots and one capacity lease, never one task per block.

    No items or fuel are consumed while idle. Stored fuel keeps burning when
    input/output changes. UI progress is sampled only for viewers. Earned recipe
    counts remain authoritative until an application experience policy claims
    them; this module does not silently discard earned XP on output extraction.
    """
    service_kind='processing'
    packet_priority=-65
    def __init__(self,inventory,*,experience=None,max_furnaces=256,block_access=True,progress_interval=.25,
                 max_steps=32,auto_tick=True,clock=time.monotonic):
        super().__init__(inventory,max_containers=max_furnaces,block_access=block_access)
        if not math.isfinite(progress_interval) or not .05<=progress_interval<=2:raise ValueError('progress interval must be .05..2')
        if type(max_steps) is not int or not 1<=max_steps<=128:raise ValueError('invalid furnace work budget')
        self.clock=clock;self.origin=clock();self.progress_ticks=max(1,math.ceil(progress_interval*20));self.max_steps=max_steps
        self.queue=DeadlineQueue(self._tick,capacity=max(1,max_furnaces),auto=auto_tick,clock=clock)
        self.processing=None;self._context=None;self.experience=experience

    def setup(self,context):
        if not self.queue.active:raise ValueError('create a new closed processing service')
        if self.experience is not None and (not self.experience._active or self.experience.server is not context.server):
            raise ValueError('install the XP service on this server first')
        super().setup(context);self._context=context;self.processing=processing_data()
        self.inventory._processing_service=self
        context.add_cleanup(self._unlink)
        self.book=recipe_book(self.inventory);self.book.add('processing',self)
        context.on(PlayerJoinEvent,self.on_join,priority=10)
        context.add_async_cleanup(self.queue.close)

    async def on_join(self,event):
        if self._live(event.player) and self.book.primary(self):await self.book.refresh(event.player)

    async def refresh(self):
        for player in tuple(self.inventory.inventories):await self.book.refresh(player)

    async def on_leave(self,event):
        await super().on_leave(event);self.book.settings.pop(event.player,None)

    def _unlink(self):
        if getattr(self.inventory,'_processing_service',None) is self:del self.inventory._processing_service
        if getattr(self,'book',None) is not None:self.book.detach(self)

    def _now_tick(self):return max(0,math.floor((self.clock()-self.origin)*20+1e-6))
    def _make_session(self,*args):return _FurnaceSession(*args)
    def _make_plan(self,session):return _FurnacePlan(session)
    def _menu_id(self,machine):return self.processing.metadata['menus'][self.processing.metadata['stations'][machine.kind]]

    def create(self,kind='furnace',title=None):
        if not self._active:raise RuntimeError('processing module is not installed')
        kind=self.processing.kind_id(kind)
        if title is None:title=('Furnace','Blast Furnace','Smoker')[kind]
        if not isinstance(title,str) or len(title)>256:raise ValueError('invalid furnace title')
        if len(self._containers)>=self.max_containers:raise MemoryError('furnace limit reached')
        # Passive reservations can be made before asyncio.run(). Scheduling work
        # still requires the application's running event loop.
        machine=Furnace(self,kind,title,self._now_tick(),None);machine.lease=self.queue.reserve(machine)
        self._containers.add(machine);return machine

    def remove(self,machine):
        self._owned(machine)
        if machine.state.burn or machine.used_recipes:raise ValueError('machine still has fuel energy or unclaimed experience')
        super().remove(machine);self.queue.discard(machine);machine.lease.abort()

    def _evict_empty_block(self):
        # Empty records created by block access are a cache. Explicit API
        # handles, material, fuel energy and earned recipe counts are owned
        # state and must never disappear under a cache capacity policy.
        for machine in tuple(self._containers):
            if (machine.implicit and machine.anchor is not None and not machine._viewers and not machine.busy and
                not any(machine._slots) and not machine.state.burn and not machine.used_recipes):
                self.remove(machine);return True
        return False

    def _source_live(self,machine):
        if not self._active or machine.retired or machine not in self._containers:return False
        if machine.anchor is None:return True
        world,x,y,z=machine.anchor
        return self.data.block(world.get_block(x,y,z)).name==machine.block_name

    def _valid(self,player,machine):return not machine.retired and super()._valid(player,machine)

    def _recipe(self,machine):return self.processing.find(machine.kind,machine.state.items[0])

    def _changed(self,machine,old_input):
        machine.generation+=1;machine.paused=False
        new=machine._slots[0]
        if (old_input is None)!=(new is None) or (old_input is not None and not old_input.same_item(new)):
            recipe=self._recipe(machine);machine.state.progress=0;machine.state.total=recipe.ticks if recipe else 200
        machine.state.tick=self._now_tick();self.wake(machine)

    async def set_item(self,machine,slot,item):
        self._owned(machine);machine.get_item(slot)
        if not self.inventory.data.valid_item(item):raise ValueError('invalid canonical furnace stack')
        await self.advance(machine)
        if not self._active or machine not in self._containers:return False
        if machine._slots[slot]==item:return False
        # Public application mutation may set any native slot, including output.
        # Player GUI uses the fuel/output restrictions in _FurnacePlan instead.
        old=machine._slots[0];machine._slots[slot]=item;machine.revision+=1
        self._changed(machine,old)
        self._notify_storage(machine.anchor)
        await self._publish(machine);return True

    def _next_ticks(self,machine):
        state=machine.state;recipe=self._recipe(machine);possible=can_cook(state,recipe,self.processing)
        if state.burn:
            delay=state.burn
            if possible:delay=min(delay,max(1,state.total-state.progress))
            elif state.progress and (state.items[0] is None or recipe is not None):delay=1
        elif state.items[0] is not None and state.items[1] is not None:
            delay=1 if ((possible and self.processing.fuel(state.items[1],machine.kind)) or (recipe is not None and state.progress)) else math.inf
        else:delay=math.ceil(state.progress/2) if state.progress else math.inf
        if machine._viewers and (state.burn or state.progress):delay=min(delay,self.progress_ticks)
        if machine.lit_pending:delay=min(delay,1)
        return delay

    def wake(self,machine):
        self._owned(machine)
        if not self._active or machine.paused:return
        delay=self._next_ticks(machine)
        if math.isfinite(delay):
            due=self.origin+(machine.state.tick+delay)*.05
            self.queue.set(machine,max(self.origin+(self._now_tick()+1)*.05,due))
        else:self.queue.discard(machine)

    def resume(self,machine=None):
        if machine is not None:
            self._owned(machine);machine.paused=False;machine.state.tick=self._now_tick();self.wake(machine)
        self.queue.resume()

    def _write_lit(self,machine,value):
        if machine.anchor is None:return None
        world,x,y,z=machine.anchor;old=world.get_block(x,y,z);block=self.data.block(old)
        if block.name!=machine.block_name:return False
        new=block.state(old,lit=value)
        if new==old:return None
        if not world.set_blocks(((x,y,z,new,False),),expected={(x,y,z):old}):return False
        return world,(x,y,z),new

    async def advance(self,machine):
        self._owned(machine)
        if not self._source_live(machine) or machine.busy or machine.paused:return False
        machine.busy=True;count=0;changed=False
        try:
            await self._flush_lit(machine)
            until=self._now_tick()
            while machine.state.tick<until and count<self.max_steps and self._source_live(machine):
                state=machine.state;recipe=self._recipe(machine);fuel=self.processing.fuel(state.items[1],machine.kind)
                span=quiet_span(state,recipe,fuel,until-state.tick,self.processing)
                if span:machine.generation+=1;continue
                generation=machine.generation;before=tuple(machine._slots);epoch=self.queue.epoch
                effective_fuel=fuel;committed_result=recipe.result if recipe else None
                plan=state.copy();consumed,completed=step(plan,recipe,effective_fuel,self.processing)
                if consumed and self.server.events.has(FurnaceBurnEvent):
                    event=await self.server.events.emit(FurnaceBurnEvent(machine,before[1],fuel))
                    if not self._source_live(machine) or generation!=machine.generation or self.queue.epoch!=epoch:return changed
                    if event.cancelled:
                        machine.paused=True;self.queue.discard(machine);return changed
                    if type(event.ticks) is not int or not 0<=event.ticks<=32767:raise ValueError('invalid furnace burn duration')
                    effective_fuel=event.ticks
                    plan=state.copy();consumed,completed=step(plan,recipe,effective_fuel,self.processing)
                if completed and self.server.events.has(FurnaceSmeltEvent):
                    event=await self.server.events.emit(FurnaceSmeltEvent(machine,recipe.index,before[0],recipe.result))
                    if not self._source_live(machine) or generation!=machine.generation or self.queue.epoch!=epoch:return changed
                    valid=self.inventory.data.valid_item(event.result) and event.result is not None
                    output=before[2]
                    valid=valid and (output is None or (output.same_item(event.result) and output.count+event.result.count<=min(64,self.inventory.data.item_stacks[event.result.item_id])))
                    committed_result=event.result if valid else recipe.result
                    plan=state.copy();consumed,completed=step(plan,recipe,effective_fuel,self.processing,
                        smelt=not event.cancelled and valid,result=event.result if valid else None)
                if not self._source_live(machine) or generation!=machine.generation or tuple(machine._slots)!=before:return changed
                lit=self._write_lit(machine,plan.burn>0)
                if lit is False:return changed
                machine._slots[:]=plan.items;plan.items=machine._slots;machine.state=plan;machine.generation+=1
                if lit:machine.lit_pending=True
                if tuple(machine._slots)!=before:machine.revision+=1;changed=True
                if fuel>0 and effective_fuel==0:
                    machine.paused=True;self.queue.discard(machine)
                if completed:machine.used_recipes[recipe.index]=min(0x7fffffff,machine.used_recipes.get(recipe.index,0)+1)
                count+=1
                if completed and self.server.events.has(FurnaceCookedEvent):
                    await self.server.events.emit(FurnaceCookedEvent(machine,recipe.index,committed_result))
                await self._flush_lit(machine)
                if machine.paused:break
            if self._source_live(machine):
                self.wake(machine);await self._publish(machine)
            return changed
        finally:
            machine.busy=False
            if changed or machine.automation_waiting:
                machine.automation_waiting=False
                self._notify_storage(machine.anchor)

    async def _flush_lit(self,machine):
        if not machine.lit_pending or not self._source_live(machine):return
        if machine.anchor is None:machine.lit_pending=False;return
        world,x,y,z=machine.anchor;pos=(x,y,z);value=world.get_block(*pos)
        await broadcast_changes(world,{pos:value})
        if world.get_block(*pos)==value:machine.lit_pending=False

    async def _tick(self,machine):
        if machine in self._containers:await self.advance(machine)

    def _click_ready(self,session):
        return self._prepare_change(session.container)

    def _prepare_change(self,machine):
        if machine.busy or not self._source_live(machine):return False
        if machine.paused:return True
        state=machine.state;remaining=self._now_tick()-state.tick
        if remaining>0:
            recipe=self._recipe(machine);fuel=self.processing.fuel(state.items[1],machine.kind)
            probe=state.copy()
            if quiet_span(probe,recipe,fuel,remaining,self.processing)!=remaining:
                self.queue.set(machine,self.clock()+.05);return False
            machine.state=probe;probe.items=machine._slots;machine.generation+=1
        return True

    def _automation_ready(self,machine):
        if self._prepare_change(machine):
            return True
        if self._source_live(machine):
            machine.automation_waiting=True
        return False

    def _automation_set(self,machine,slot,item):
        old=machine._slots[0]
        machine._apply_slots(((slot,item),))
        self._changed(machine,old)

    def _click_committed(self,session,changes):
        if not any(slot<3 for slot,old,new in changes):return
        machine=session.container;old=next((old for slot,old,new in changes if slot==0),machine._slots[0])
        for slot,previous,current in changes:
            if slot==2 and previous is not None:
                count=previous.count-(current.count if current is not None else 0)
                if count>0:award_stat(session.player,'crafted',previous.item_id,count)
        self._changed(machine,old)

    async def _click(self,session,packet):
        await self.advance(session.container)
        await super()._click(session,packet)

    async def _prepare_click(self,session,changes):
        if self.experience is None or not self.experience._active:return None
        if not session.container.used_recipes:return None
        taken=any(slot==2 and old is not None and (new is None or new.count<old.count) for slot,old,new in changes)
        if not taken:return None
        from .furnace_experience import prepare_claim
        try:receipt=await prepare_claim(self,session.container,session.player)
        except MemoryError:return False
        return receipt if receipt is not None else False

    async def claim_experience(self,machine,player=None):
        from .furnace_experience import prepare_claim
        receipt=await prepare_claim(self,machine,player)
        if receipt is None:return None
        try:
            if not receipt.valid():return None
            receipt.commit();await receipt.publish();return receipt.amount
        finally:receipt.abort()

    async def prepare_block_drops(self,event):
        await super().prepare_block_drops(event)
        if event.cancelled or self.experience is None or not self.experience._active:return
        from .furnace_experience import prepare_claim
        for position,old,new in event.changes:
            machine=self._blocks.get((event.player.instance,*position))
            if machine is None or not machine.used_recipes or self.data.block(new).name==machine.block_name:continue
            try:receipt=await prepare_claim(self,machine)
            except MemoryError:event.cancelled=True;return
            if receipt is None:event.cancelled=True;return
            try:event.add_effect(receipt)
            except BaseException:receipt.abort();raise

    async def open(self,player,machine):
        self._owned(machine);await self.advance(machine)
        token=_WRITING.set((self,player))
        try:
            opened=await super().open(player,machine)
            if self._active and machine in self._containers:self.wake(machine)
            return opened
        finally:_WRITING.reset(token)

    async def _send_content(self,session,*,force=False):
        token=_WRITING.set((self,session.player))
        try:await super()._send_content(session,force=force)
        finally:_WRITING.reset(token)

    async def _send_properties(self,session,force=False):
        state=session.container.state;values=(state.burn,state.burn_total,state.progress,state.total)
        previous=session.properties
        for key,value in enumerate(values):
            if session.closed or self._sessions.get(session.player) is not session:return
            if force or previous is None or previous[key]!=value:
                await session.player.connection.send(WindowProperty(session.window,key,value))
        if not session.closed:session.properties=values

    async def close_player(self,player,*,send=True):
        session=self._sessions.get(player)
        reentrant=session is not None and _WRITING.get()==(self,player) and session.lock.locked()
        await super().close_player(player,send=send and not reentrant)
        if reentrant and not player.connection.closing:await player.connection.close()
        if session is not None and self._active and session.container in self._containers:self.wake(session.container)

    async def on_packet(self,event):
        if event.handled or not self._live(event.player) or self.inventory.inventories.get(event.player) is not event.inventory:return
        player,packet=event.player,event.packet;session=self._sessions.get(player)
        if isinstance(packet,(RecipeBookState,RecipeSeen)):
            if self.book.primary(self):event.handled=True;await self.book.packet(player,packet)
            return
        if session is not None:
            if isinstance(packet,CraftRecipeRequest):
                from .processing_autofill import autofill
                event.handled=True;await autofill(self,player,session,packet);return
            if isinstance(packet,(ContainerClick,CloseContainer,UseItemOn,UseItem,PlayerDigging,PickBlock)):
                await super().on_packet(event)
            return
        if not self.block_access or not isinstance(packet,UseItemOn) or event.inventory.sneaking:return
        if (packet.sequence<0 or packet.hand not in (0,1) or not 0<=packet.face<6 or packet.border_hit or
            not all(math.isfinite(v) and 0<=v<=1 for v in packet.cursor) or not self.inventory.reachable(player,packet.location)):return
        state=player.instance.get_block(*packet.location);block=self.data.block(state)
        if block.name not in self.processing.metadata['stations']:return
        event.handled=True
        try:
            machine=self._machine_at(player.instance,packet.location,block.name,create=True)
            if machine is not None:
                await self.open(player,machine)
        finally:await player.connection.send(BlockAck(packet.sequence))

    def _machine_at(self,world,position,name,*,create=False):
        key=(world,*position)
        machine=self._blocks.get(key)
        if machine is not None:
            return machine if machine.block_name==name and self._source_live(machine) else None
        if not create or not self._active or not self.block_access or name not in self.processing.metadata['stations']:
            return None
        try:
            if len(self._containers)>=self.max_containers:self._evict_empty_block()
            machine=self.create(name)
        except MemoryError:
            return None
        machine.anchor=key;machine.block_name=name;machine.implicit=True
        self._blocks[key]=machine;self._refresh_watchers()
        return machine

    async def on_blocks(self,event):
        for pos,old,new in event.changes:
            machine=self._blocks.get((event.instance,*pos))
            if machine is not None and self.data.block(new).name!=machine.block_name:
                self.queue.discard(machine);machine.state.burn=0;machine.state.progress=0;machine.paused=True
                machine.retired=True;machine.lit_pending=False;machine.generation+=1
                self._blocks.pop((event.instance,*pos),None)
                for player in tuple(machine._viewers):await self.close_player(player)
                # A raw replacement without a prepared drop cannot silently
                # delete contents or earned recipe counts. Keep bounded custody.
                if not any(machine._slots) and not machine.used_recipes:self.remove(machine)
        self._refresh_watchers()

    async def close(self):
        self.book.detach(self)
        try:await super().close()
        finally:
            await self.queue.close()
            for player in tuple(self.inventory.inventories):await self.book.refresh(player)
