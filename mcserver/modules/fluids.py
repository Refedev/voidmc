"""Optional bounded liquid deadlines shared by water and lava."""
import asyncio
from contextvars import ContextVar
import heapq
import itertools
import math
import random
import time

from ..events import BlockInteractEvent,BlocksChangedEvent,FluidFlowEvent
from ..protocol.packets.gameplay import LevelEvent
from ..world.lava import LavaRules
from ..world.water import WaterRules
from .block_rules import BlockPlan,FACES,_Context,offset,PlanRejected
from .block_interaction import broadcast_changes
from .sugar_cane import prepare_cane_checks

_FLOW_OWNER=ContextVar('water_flow_owner',default=None)


class _QueueEffect:
    """Reserve distinct queue keys before a world transaction can commit."""
    __slots__=('module','keys','epoch','done')
    def __init__(self,module,keys):
        self.module,self.keys,self.epoch,self.done=module,keys,module._epoch,False
    def valid(self):
        return not self.done and self.module._active and self.module._epoch==self.epoch and all(
            self.module.server.instances.get(key[0].name) is key[0] for key in self.keys)
    def abort(self):
        if not self.done and self.module._epoch==self.epoch:
            for key in self.keys:self.module._release(key)
        self.done=True
    def commit(self, slow_lava=None):
        module=self.module
        if not self.valid():raise RuntimeError('fluid queue reservation expired')
        now=module.clock()
        for key in self.keys:
            if key in module._pending:module._release(key)
            else:
                delay=module.step_delay if len(key)==4 else module.lava_rules.profile(key[0])[0]
                if key==slow_lava:delay*=4
                module._pending.add(key)
                heapq.heappush(module._heap,(now+delay,next(module._serial),key))
        self.done=True;module._wake.set();module._ensure_worker()
    async def publish(self):pass


class WaterFlowModule:
    """Water spread with optional lava flow and contact reactions.

    Player block plans reserve queue space through BlockInteractEvent effects.
    Direct Instance writes remain synchronous/no-events: call wake(instance,pos)
    afterwards, or use await set_block(). Stable liquids have no scheduler data.
    At a resource limit the current frontier is retained and simulation pauses;
    resume() retries after the application adjusts its budgets.
    """
    def __init__(self,items=None,*,max_pending=8192,updates_per_step=64,work_ms=3.,step_delay=.25,
                 source_conversion=True,slope_limit=4,auto_tick=True,clock=time.monotonic,rng=None,
                 lava=False,lava_source_conversion=None):
        if type(max_pending) is not int or not 64<=max_pending<=131072:raise ValueError('max_pending must be 64..131072')
        if type(updates_per_step) is not int or not 1<=updates_per_step<=1024:raise ValueError('updates_per_step must be 1..1024')
        if not math.isfinite(work_ms) or not 0<work_ms<=100 or not math.isfinite(step_delay) or not .001<=step_delay<=10:
            raise ValueError('invalid fluid scheduling budget')
        self.rules=WaterRules(source_conversion=source_conversion,slope_limit=slope_limit)
        self.lava_rules=LavaRules(self.rules,source_conversion=lava_source_conversion) if lava else None
        self.items=items;self.max_pending,self.updates_per_step=max_pending,updates_per_step
        self.work_ms,self.step_delay,self.auto_tick,self.clock=work_ms,step_delay,bool(auto_tick),clock
        self.rng=random.Random() if rng is None else rng
        self._pending=set();self._tickets={};self._heap=[];self._serial=itertools.count()
        self._worker=None;self._wake=asyncio.Event();self._lock=asyncio.Lock()
        self._active=False;self._epoch=0;self.server=None;self._context=None
        self.paused_reason=None;self.worker_error=None;self._loot=None

    def setup(self,context):
        if self._active:raise ValueError('fluid module already installed')
        handles=getattr(context.server,'_water_handles',None)
        if handles:raise ValueError('only one fluid policy may be installed')
        if self.items is not None and (not self.items._active or self.items.server is not context.server):
            raise ValueError('install item service on this server first')
        if handles is None:handles=context.server._water_handles=[]
        handles.append(context);context.add_cleanup(lambda:handles.remove(context))
        self.server=context.server;self._context=context;self._active=True;self._epoch+=1
        if self.lava_rules is not None:self.server._fluid_contacts=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(self.server.observe_instance_removals(self._forget_world))
        if self.items is not None:context.add_cleanup(self.items._context.add_async_cleanup(context.aclose))
        context.on(BlockInteractEvent,self.on_plan,priority=50)
        context.on(BlocksChangedEvent,self.on_blocks,priority=-50)

    def _clear(self):
        if getattr(self.server,'_fluid_contacts',None) is self:del self.server._fluid_contacts
        self._active=False;self.server=None

    def _forget_world(self,instance):
        keys=[key for key in self._pending if key[0] is instance]
        if not keys:return
        for key in keys:
            self._pending.remove(key);self._release(key)
        self._heap[:]=[item for item in self._heap if item[2][0] is not instance]
        heapq.heapify(self._heap);self._wake.set()

    @property
    def pending_count(self):return len(self._pending)
    @property
    def reserved_count(self):return sum(self._tickets.values())-len(self._pending)

    def _release(self,key):
        count=self._tickets[key]-1
        if count:self._tickets[key]=count
        else:self._tickets.pop(key)

    def _reserve(self,keys):
        if not self._active:raise RuntimeError('fluid module is not installed')
        keys=tuple(dict.fromkeys(keys))
        if any(self.server.instances.get(key[0].name) is not key[0] for key in keys):raise ValueError('foreign or removed instance')
        if len(self._tickets)+sum(key not in self._tickets for key in keys)>self.max_pending:
            raise MemoryError('fluid update queue limit reached')
        if self.auto_tick and keys:asyncio.get_running_loop()
        for key in keys:self._tickets[key]=self._tickets.get(key,0)+1
        return _QueueEffect(self,keys)

    def _work_keys(self,instance,changes):
        positions=set()
        for position in changes:
            positions.add(position);positions.update(offset(position,direction) for direction in FACES)
        encoder=instance.encoder;keys=[]
        for position in sorted(positions):
            x,y,z=position
            if not encoder.min_y<=y<encoder.min_y+encoder.height or abs(x)>=30000000 or abs(z)>=30000000:continue
            state=changes[position] if position in changes else instance.get_block(*position)
            if not self.rules.basic.fluid(state):continue
            if self.lava_rules is not None and self.lava_rules.level(state) is not None:
                keys.append((instance,*position,'lava'))
            elif self.rules.level(state) is not None:keys.append((instance,*position))
        return keys

    def wake(self,instance,position):
        instance._coordinates(*position)
        effect=self._reserve(self._work_keys(instance,{tuple(position):instance.get_block(*position)}))
        effect.commit();return len(effect.keys)

    async def set_block(self,instance,position,state):
        """Convenience edit, live publish and fluid wake without loot."""
        position=tuple(position);instance._coordinates(*position)
        from ..world.blocks import validate_state
        validate_state(state)
        old=instance.get_block(*position)
        changes={position:state}
        expected={position:old}
        steam=()
        if self.lava_rules is not None:
            ctx=_Context(instance)
            ctx.put(position,state)
            steam=self.lava_rules.contacts(ctx)
            if steam:
                self.rules.blocks.finish(BlockPlan(ctx,'fluid_edit',(position,)))
                changes,expected=ctx.changes,ctx.expected
        effect=self._reserve(self._work_keys(instance,changes))
        cane_checks=None
        try:
            if steam or state!=old:cane_checks=prepare_cane_checks(instance,changes)
            if steam:
                if not instance.set_blocks(self._updates(changes),expected=expected):return False
            elif not instance.set_block(*position,state,fluid=self.rules.basic.fluid(state)):return False
            if cane_checks is not None:cane_checks.commit()
            effect.commit()
            try:
                if self.server.events.has(BlocksChangedEvent):
                    await self.server.events.emit(BlocksChangedEvent(instance,tuple(
                        (pos,expected[pos],new) for pos,new in changes.items())))
                await broadcast_changes(instance,changes,previous=expected)
            finally:
                if steam:await self._publish_steam(instance,steam)
            return True
        finally:
            if cane_checks is not None:cane_checks.abort()
            effect.abort()

    def _updates(self,changes):
        return ((x,y,z,state,self.rules.basic.fluid(state)) for (x,y,z),state in changes.items())

    def prepare_contacts(self,plan):
        if not self._active:return None
        steam=self.lava_rules.contacts(plan.context)
        if not steam:return None
        self.rules.blocks.finish(plan)
        return _SteamEffect(self,plan.context.instance,steam)

    async def _publish_steam(self,instance,positions):
        if not instance.players:return
        packets=tuple(LevelEvent(self.lava_rules.data.fizz,pos,0) for pos in positions)
        for player in tuple(instance.players):
            connection=player.connection
            for packet in packets:
                x,y,z=packet.location
                def current():
                    if (player.instance is instance and not connection.closing and connection.play_joined
                            and player.has_chunk(x//16,z//16)
                            and sum((a-b)**2 for a,b in zip(player.position,(x,y,z))) < 64**2):
                        return packet
                    return None
                if current() is None:continue
                try:
                    async with asyncio.timeout(.25):
                        await connection._send_current(current)
                except (ConnectionError,OSError,asyncio.TimeoutError):
                    await connection.close()
                    break

    def on_plan(self,event):
        if event.cancelled or not event.changes or not self._active:return
        instance=event.player.instance;changes={position:new for position,old,new in event.changes}
        try:effect=self._reserve(self._work_keys(instance,changes))
        except MemoryError:
            event.cancelled=True;return
        if effect.keys:
            try:event.add_effect(effect)
            except BaseException:effect.abort();raise
        else:effect.abort()

    def on_blocks(self,event):
        if not self._active:return
        keys=self._work_keys(event.instance,{position:new for position,old,new in event.changes})
        if all(key in self._pending for key in keys):return
        # Normal player/fluid transactions already own their keys. Other world
        # policies must reserve them or handle an explicit wake() budget error.
        try:
            effect=self._reserve(keys);effect.commit()
        except MemoryError:
            from ..log import get_logger
            self.worker_error='unreserved external fluid update exceeded queue limit'
            get_logger('fluids').error(self.worker_error)

    async def _apply(self,instance,position,lava=False):
        if not self._active or self.server.instances.get(instance.name) is not instance:return False
        rules = self.lava_rules if lava else self.rules
        conversion = rules.can_convert(instance)
        if lava:
            plan,steam=self.lava_rules.plan(instance,position)
        else:
            plan,steam=self.rules.plan(instance,position),()
        ctx=plan.context
        if self.lava_rules is not None and (contacts:=self.lava_rules.contacts(ctx)):
            steam+=contacts
            self.rules.blocks.finish(plan)
        if not plan.changes and not steam:return False
        rising=lava and self.lava_rules.rises(ctx,position)
        event_changes=tuple((pos,plan.expected[pos],state) for pos,state in plan.changes.items())
        if self.server.events.has(FluidFlowEvent):
            event=await self.server.events.emit(FluidFlowEvent(instance,position,event_changes))
            if (event.cancelled or event.instance is not instance or event.position!=position
                    or event.changes!=event_changes):return False
        if not self._active or self.server.instances.get(instance.name) is not instance:return False
        if rules.can_convert(instance) != conversion:
            key = (instance,*position,'lava') if lava else (instance,*position)
            self._reserve((key,)).commit()
            return False
        if not plan.changes:
            # A non-liquid water-bearing block can make the native fizz alone.
            if any(instance.get_block(*pos)!=old for pos,old in plan.expected.items()):return False
            await self._publish_steam(instance,steam)
            return True
        effect=self._reserve(self._work_keys(instance,plan.changes));batch=cane_checks=None
        try:
            if self.items is not None and not lava:
                drops=[]
                for pos,old,new in event_changes:
                    block=self.rules.data.block(old)
                    replacement=self.rules.data.block(new)
                    if (block.name in ('air','cave_air','void_air','water','lava','kelp','kelp_plant','seagrass','tall_seagrass','bubble_column')
                        or replacement is block or self.rules.blocks.crops.same_stem(block.name,replacement.name)):continue
                    if self._loot is None:
                        from ..world.loot import block_loot
                        self._loot=block_loot()
                    for stack in self._loot.roll(old,None,pos,ctx.original,self.rng):
                        drops.append((stack,tuple(v+.5 for v in pos),(0.,0.,0.)))
                        if len(drops)>128:raise PlanRejected('water drop batch limit reached')
                if drops:batch=self.items.reserve(instance,drops);batch.prepare()
            if not effect.valid() or (batch is not None and not batch.valid()):return False
            slow_lava=(instance,*position,'lava') if rising and self.rng.randrange(4) else None
            cane_checks=prepare_cane_checks(instance,plan.changes)
            if not instance.set_blocks(self._updates(plan.changes),expected=plan.expected):return False
            if cane_checks is not None:cane_checks.commit()
            if batch is not None:batch.commit()
            effect.commit(slow_lava)
            try:
                if self.server.events.has(BlocksChangedEvent):await self.server.events.emit(BlocksChangedEvent(instance,event_changes))
                await broadcast_changes(instance,plan.changes,previous=plan.expected)
            finally:
                try:
                    if steam:await self._publish_steam(instance,steam)
                finally:
                    if batch is not None:await batch.publish()
            return True
        finally:
            if cane_checks is not None:cane_checks.abort()
            effect.abort()
            if batch is not None:batch.abort()

    async def tick(self):
        if not self._active or self.paused_reason:return 0
        count=0;started=time.perf_counter();token=_FLOW_OWNER.set(self)
        try:
            async with self._lock:
                while self._active and self._heap and self._heap[0][0]<=self.clock():
                    deadline,serial,key=heapq.heappop(self._heap);self._pending.remove(key)
                    epoch=self._epoch
                    try:await self._apply(key[0],key[1:4],len(key)==5)
                    except (MemoryError,ValueError) as error:
                        # Keep this exact frontier. Do not silently lose water
                        # work, evict authoritative blocks or spin while full.
                        if self._active and self.server.instances.get(key[0].name) is key[0]:
                            effect=self._reserve((key,));effect.commit();self.paused_reason=str(error)
                        break
                    except BaseException:
                        # An interrupted event/drain must not erase the only
                        # pending frontier. Shutdown changes epoch and clears it.
                        if self._active and self.server.instances.get(key[0].name) is key[0]:
                            effect=self._reserve((key,));effect.commit()
                        raise
                    finally:
                        if epoch==self._epoch:self._release(key)
                    count+=1
                    if count>=self.updates_per_step or (time.perf_counter()-started)*1000>=self.work_ms:break
        finally:_FLOW_OWNER.reset(token)
        return count

    def _ensure_worker(self):
        if self._active and self.auto_tick and self._heap and self._worker is None and not self.paused_reason:
            self._worker=asyncio.create_task(self._run(),name='fluid-deadlines')

    async def _run(self):
        try:
            while self._active and self.auto_tick and self._heap and not self.paused_reason:
                self._wake.clear();await self.tick()
                if not self._heap or self.paused_reason:break
                delay=max(0.,self._heap[0][0]-self.clock())
                if delay==0:await asyncio.sleep(0)
                else:
                    try:await asyncio.wait_for(self._wake.wait(),delay)
                    except asyncio.TimeoutError:pass
        except Exception as error:
            from ..log import get_logger
            self.worker_error=str(error);self.paused_reason='fluid worker error'
            get_logger('fluids').exception('Fluid worker paused; inspect worker_error')
        finally:self._worker=None

    def resume(self,*,max_pending=None):
        if max_pending is not None:
            if type(max_pending) is not int or not max(64,len(self._tickets))<=max_pending<=131072:
                raise ValueError('invalid fluid queue capacity')
            self.max_pending=max_pending
        self.paused_reason=None;self.worker_error=None;self._wake.set();self._ensure_worker()

    async def close(self):
        self._active=False;self._epoch+=1;self._wake.set()
        worker=self._worker
        if worker is not None and worker is not asyncio.current_task() and _FLOW_OWNER.get() is not self:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
            if self._worker is worker:self._worker=None
        self._pending.clear();self._tickets.clear();self._heap.clear()


class _SteamEffect:
    """Publish the effect of an already prepared player reaction after commit."""
    __slots__=('module','instance','positions','epoch')

    def __init__(self,module,instance,positions):
        self.module,self.instance,self.positions=module,instance,positions
        self.epoch=module._epoch

    def valid(self):
        return (self.module._active and self.module._epoch==self.epoch
                and self.module.server.instances.get(self.instance.name) is self.instance)

    def abort(self):pass
    def commit(self):pass

    async def publish(self):
        if self.valid():await self.module._publish_steam(self.instance,self.positions)
