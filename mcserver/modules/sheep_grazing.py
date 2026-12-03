"""Loaded-chunk sheep grazing with aggregated chance checks and two eat deadlines."""
from dataclasses import dataclass
import asyncio,math,random
from ..deadlines import DeadlineQueue
from ..gamerules import world_game_rule
from ..events import (AnimalGrazeEvent,BlocksChangedEvent,EntityBabyChangedEvent,EntityDeathEvent,
                      PlayerViewEvent,PlayerLeaveEvent,PlayerWorldResetEvent)
from ..protocol.packets.gameplay import LevelEvent
from ..protocol.packets.vitals import EntityStatus
from ..world.sheep import sheep_data,waiting_checks
from .block_interaction import broadcast_changes

@dataclass(slots=True)
class _Graze:
    grid:float
    due:float
    phase:int=0
    end:float=0.
    paused:object=None
    dirty:object=None
    announced:bool=False

class SheepGrazingModule:
    def __init__(self,products,age,*,max_active=128,mob_griefing=True,can_eat=None,auto_tick=True,rng=None):
        if type(max_active) is not int or not 1<=max_active<=4096:raise ValueError('invalid grazing budget')
        if type(mob_griefing) is not bool and not callable(mob_griefing):raise TypeError('mob_griefing must be bool or synchronous predicate')
        if can_eat is not None and not callable(can_eat):raise TypeError('can_eat must be synchronous')
        self.products,self.age,self.entities=products,age,products.entities
        self.max_active,self.mob_griefing,self.can_eat=max_active,mob_griefing,can_eat
        self.rng=random.Random() if rng is None else rng
        self.queue=DeadlineQueue(self._step,capacity=max_active,fanout=8,auto=auto_tick,clock=self.entities.clock)
        self._records={};self._active=False;self._context=None

    def setup(self,context):
        providers=(self.products,self.age,self.entities)
        if (self._context is not None or self.age.entities is not self.entities or any(
                not p._active or p._context is None or p._context._closed or p._context.server is not context.server for p in providers)):
            raise ValueError('install matching sheep providers first')
        if getattr(self.entities,'_grazing',None) is not None:raise ValueError('grazing policy already installed')
        self.data=sheep_data();self._context=context;self._active=True;self.entities._grazing=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        for provider in providers:context.add_cleanup(provider._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self.forget))
        context.add_cleanup(self.entities.observe_cell_changes(lambda entity,old,new:self.update(entity)))
        context.on(EntityBabyChangedEvent,self.on_baby)
        context.on(EntityDeathEvent,lambda event:self.forget(event.entity))
        for kind in (PlayerViewEvent,PlayerLeaveEvent,PlayerWorldResetEvent):context.on(kind,self.on_view)

    def _clear(self):
        self._active=False
        if getattr(self.entities,'_grazing',None) is self:del self.entities._grazing

    def _live(self,entity):return self._active and self.entities.contains(entity) and not entity.dead and entity.kind.name=='sheep'
    def _loaded(self,entity,excluded=None):
        _,x,z=self.entities._cell(entity)
        return any(p is not excluded and p.connection.play_joined and not p.connection.closing and p.has_chunk(x,z) for p in entity.instance.players)

    def track(self,entity):
        if not self._live(entity):raise ValueError('active living sheep required')
        if entity in self._records:return False
        if len(self._records)>=self.max_active:raise MemoryError('grazing sheep limit reached')
        if entity.baby:self.age.track(entity)
        now=self.entities.clock();record=_Graze(now,now)
        self._records[entity]=record
        try:self._wait(entity,record)
        except BaseException:
            self._records.pop(entity,None);self.queue.discard(entity);raise
        return True

    def forget(self,entity):
        self._records.pop(entity,None);self.queue.discard(entity)
        if not self._records:self._records.clear()

    def is_grazing(self,entity):
        record=self._records.get(entity)
        return record is not None and record.phase!=0

    def _wait(self,entity,record,*,next_check=False):
        now=self.entities.clock();step=self.data['ai_step']
        if record.paused is not None:
            record.grid+=now-record.paused;record.paused=now
        grid=record.grid+math.ceil(max(0.,now-record.grid)/step-1e-8)*step
        if next_check and grid<=now+1e-8:grid+=step
        bound=self.data['baby_bound'] if entity.baby else self.data['adult_bound']
        record.phase=0;record.end=0.;record.due=grid+waiting_checks(bound,self.rng.random())*step
        self.update(entity)

    def update(self,entity,excluded=None):
        record=self._records.get(entity)
        if record is None or not self._active:return
        now=self.entities.clock()
        if self._loaded(entity,excluded):
            if record.paused is not None:
                shift=now-record.paused;record.grid+=shift;record.due+=shift
                if record.end:record.end+=shift
                record.paused=None
            pending=self.queue.pending.get(entity)
            if pending is None or pending[0]!=record.due:self.queue.set(entity,record.due)
        else:
            if record.paused is None:record.paused=now
            self.queue.discard(entity)

    def on_view(self,event):
        excluded=event.player if isinstance(event,(PlayerLeaveEvent,PlayerWorldResetEvent)) else None
        for entity in tuple(self._records):
            if excluded is not None or entity.instance is event.player.instance:self.update(entity,excluded)

    def on_baby(self,event):
        record=self._records.get(event.entity)
        if record is not None:
            if event.entity.baby:self.age.track(event.entity)
            if record.phase==0:self._wait(event.entity,record)

    def _allowed(self,entity):
        if self.can_eat is not None:return bool(self.can_eat(entity))
        farm=getattr(self.products.inventory,'_farm_animals',None)
        return farm is None or not farm.is_in_love(entity)

    def _grief(self,entity,pos):
        result=self.mob_griefing(entity,pos) if callable(self.mob_griefing) else self.mob_griefing
        if type(result) is not bool:raise ValueError('mob_griefing predicate must return bool')
        return result and world_game_rule(entity.instance, 'mob_griefing', True)

    def _food(self,entity):
        x,y,z=map(math.floor,entity.position);world=entity.instance;encoder=world.encoder
        state=world.get_block(x,y,z)
        if state in self.data['edible']:return (x,y,z),state,0,state
        if y>encoder.min_y:
            pos=(x,y-1,z);state=world.get_block(*pos)
            if state in self.data['grass']:return pos,state,self.data['dirt'],self.data['grass_default']
        return None

    async def _effect(self,entity,pos,state):
        world=entity.instance;packet=LevelEvent(2001,pos,state)
        peers=tuple(p for p in world.players if p.connection.play_joined and not p.connection.closing and
            p.has_chunk(pos[0]//16,pos[2]//16) and sum((a-b)**2 for a,b in zip(p.position,pos))<64**2)
        async def send(player):
            if player.instance is not world or not player.has_chunk(pos[0]//16,pos[2]//16):return
            try:await asyncio.wait_for(player.connection.send(packet),.25)
            except (ConnectionError,OSError,asyncio.TimeoutError):await player.connection.close()
        for start in range(0,len(peers),16):await asyncio.gather(*(send(p) for p in peers[start:start+16]))

    async def _publish_dirty(self,entity,record):
        world,pos,old,new,effect,changed=record.dirty
        try:
            if changed and not record.announced:
                record.announced=True
                if self._context.server.events.has(BlocksChangedEvent):
                    await self._context.server.events.emit(BlocksChangedEvent(world,((pos,old,new),)))
        finally:
            try:
                if changed:
                    await self._effect(entity,pos,effect)
                    current=world.get_block(*pos)
                    await broadcast_changes(world,{pos:current},previous={pos:old})
            finally:
                if self.entities.contains(entity):await self.entities.refresh_metadata(entity)
        record.dirty=None;record.announced=False

    async def _consume(self,entity,record):
        food=self._food(entity)
        if food is None or not self._allowed(entity):return
        pos,old,new,effect=food;world=entity.instance;revision=entity._revision;point=entity.position
        event=AnimalGrazeEvent(entity,pos,old,new,self._grief(entity,pos))
        if self._context.server.events.has(AnimalGrazeEvent):await self._context.server.events.emit(event)
        if (not self._live(entity) or self._records.get(entity) is not record or record.paused is not None or not self._loaded(entity)
            or entity._revision!=revision or entity.position!=point or not self._allowed(entity)
            or event.cancelled or (event.entity,event.position,event.old_state,event.new_state)!=(entity,pos,old,new)
            or self._food(entity)!=food):return
        if type(event.change_block) is not bool:raise ValueError('change_block must be bool')
        changed=event.change_block and self._grief(entity,pos)
        if changed and not world.set_blocks(((*pos,new,False),),expected={pos:old}):return
        value=self.products.wool_state(entity)
        if value&16:self.products._put(entity,value&15)
        if entity.baby:
            self.age.track(entity);self.age.accelerate(entity,self.data['growth_seconds'],forced=False)
        record.phase=2;record.due=record.end
        record.dirty=(world,pos,old,new,effect,changed);record.announced=False
        await self._publish_dirty(entity,record)

    async def _step(self,entity):
        record=self._records.get(entity)
        if record is None:return
        if not self._live(entity):self.forget(entity);return
        self.update(entity)
        if record.paused is not None:return
        if record.dirty is not None:await self._publish_dirty(entity,record)
        if record.phase==0:
            if not self._allowed(entity) or self._food(entity) is None:self._wait(entity,record,next_check=True);return
            now=self.entities.clock();record.phase=1;record.end=now+self.data['cycle_seconds'];record.due=now+self.data['consume_seconds']
            self.queue.set(entity,record.due)
            await self.entities.refresh(instance=entity.instance)
            await self.entities._publish(entity,(EntityStatus(entity.entity_id,self.data['status']),))
            return
        if record.phase==1:
            await self._consume(entity,record)
            if record.paused is not None or not self._active:return
            record.phase=2;record.due=record.end
        if self._records.get(entity) is not record or not self._active:return
        if self.entities.clock()>=record.end:self._wait(entity,record)
        else:self.queue.set(entity,record.due)

    async def tick(self):return await self.queue.step()
    def resume(self):self.queue.resume()
    async def close(self):
        self._active=False;await self.queue.close();self._records.clear()
