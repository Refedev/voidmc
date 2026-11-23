"""Optional loaded-chunk growth deadlines for ageable babies."""
import math
from ..deadlines import DeadlineQueue
from ..events import EntityDeathEvent,EntityBabyChangedEvent,PlayerViewEvent,PlayerLeaveEvent,PlayerWorldResetEvent
from ..world.experience import f32

def feeding_seconds(ticks):
    if type(ticks) is not int or ticks<0:raise ValueError('non-negative age ticks required')
    return int(f32(f32(ticks//20)*f32(.1)))

class _Age:
    __slots__=('remaining','started','forced','cooldown')
    def __init__(self,seconds=1200.,*,cooldown=False):
        self.remaining=seconds;self.started=None;self.forced=0.;self.cooldown=cooldown

class EntityAgeModule:
    def __init__(self,entities,*,auto_tick=True):
        self.entities=entities
        self.queue=DeadlineQueue(self._grow,capacity=entities.max_entities,auto=auto_tick,clock=entities.clock)
        self._active=False;self._ages={};self._context=None

    def setup(self,context):
        parent=self.entities._context
        if self._context is not None or parent is None or parent._closed or not self.entities._active or parent.server is not context.server:
            raise ValueError('install matching living entities first')
        if getattr(self.entities,'_age_service',None) is not None:raise ValueError('growth provider already installed')
        self._active=True;self._context=context;self.entities._age_service=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.queue.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self.forget))
        context.on(EntityDeathEvent,lambda event:self.forget(event.entity))
        context.on(EntityBabyChangedEvent,self.on_baby)
        for kind in (PlayerViewEvent,PlayerLeaveEvent,PlayerWorldResetEvent):context.on(kind,self.on_view)

    def _clear(self):
        self._active=False
        self._ages.clear()
        if getattr(self.entities,'_age_service',None) is self:del self.entities._age_service

    def track(self,entity):
        if not self._active or not self.entities.contains(entity):raise ValueError('active living entity required')
        if not entity.baby or not entity.kind.ageable:return False
        if entity in self._ages:
            if not self._ages[entity].cooldown:return False
            self.forget(entity)
        if len(self._ages)>=self.entities.max_entities:raise MemoryError('baby age capacity reached')
        self._ages[entity]=_Age()
        self.update(entity)
        return True

    def forget(self,entity):
        self._ages.pop(entity,None);self.queue.discard(entity)
        if not self._ages:self._ages.clear()

    def remaining_ticks(self,entity):
        record=self._ages.get(entity)
        if record is None:return 0
        elapsed=0. if record.started is None else self.entities.clock()-record.started
        return max(0,math.ceil((record.remaining-elapsed)*20-1e-7))

    def cooldown(self,entity,seconds):
        if not math.isfinite(seconds) or seconds<=0:raise ValueError('positive cooldown required')
        if not self._active or not self.entities.contains(entity):raise ValueError('active living entity required')
        if entity not in self._ages and len(self._ages)>=self.entities.max_entities:raise MemoryError('age capacity reached')
        self.queue.discard(entity)
        self._ages[entity]=_Age(seconds,cooldown=True)
        self.update(entity)

    def accelerate(self,entity,seconds,*,forced=True):
        if type(seconds) is not int or seconds<0:raise ValueError('non-negative whole seconds required')
        if type(forced) is not bool:raise ValueError('forced must be boolean')
        record=self._ages.get(entity)
        if record is None or record.cooldown or not entity.baby:return False
        ticks=self.remaining_ticks(entity)
        after=max(0,ticks-seconds*20)
        record.remaining=after/20
        if forced:record.forced+=(ticks-after)/20
        record.started=None
        self.queue.discard(entity);self.update(entity)
        return True

    def update(self,entity,excluded=None):
        record=self._ages.get(entity)
        if record is None:return
        cx,cz=math.floor(entity.position[0])//16,math.floor(entity.position[2])//16
        loaded=any(p is not excluded and p.connection.play_joined and not p.connection.closing and p.has_chunk(cx,cz)
                   for p in entity.instance.players)
        now=self.entities.clock()
        if loaded and record.started is None:
            self.queue.set(entity,now+record.remaining);record.started=now
        elif not loaded and record.started is not None:
            record.remaining=max(0.,record.remaining-(now-record.started));record.started=None
            self.queue.discard(entity)

    def on_view(self,event):
        excluded=event.player if isinstance(event,(PlayerLeaveEvent,PlayerWorldResetEvent)) else None
        for entity in tuple(self._ages):
            if excluded is not None or entity.instance is event.player.instance:self.update(entity,excluded)

    def on_baby(self,event):
        if event.entity.baby and event.entity in self._ages:
            self.forget(event.entity);self.track(event.entity)

    async def _grow(self,entity):
        if not self._active or not self.entities.contains(entity) or entity.dead:return
        self.update(entity)
        if entity not in self._ages or self._ages[entity].started is None:return
        record=self._ages[entity]
        if record.cooldown:
            self.forget(entity)
            return
        matured_at=record.started+record.remaining
        if entity.baby:await self.entities.set_baby(entity,False)
        else:await self.entities.refresh(instance=entity.instance)
        if self._ages.get(entity) is not record:return
        if entity.baby:
            if self._active and self.entities.contains(entity):
                self.forget(entity);self.track(entity)
            return
        cooldown=record.forced-max(0.,self.entities.clock()-matured_at)
        if cooldown>0 and self._active and self.entities.contains(entity):
            self.cooldown(entity,cooldown)
        else:self.forget(entity)

    async def tick(self):return await self.queue.step()
