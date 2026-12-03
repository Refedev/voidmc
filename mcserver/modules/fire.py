"""Opt-in living fire timers; one bounded deadline only while an actor burns."""
import math
from ..deadlines import DeadlineQueue
from ..events import PlayerLeaveEvent,PlayerDeathEvent,PlayerWorldResetEvent,EntityDeathEvent,PlayerFlagsEvent
from ..player import Player
from ..world.experience import f32
from ..world.fire import fire_data,fluid_data,ignition_ticks,body_fluids
from .entities import LivingEntity

class _Burn:
    __slots__=('ticks',)
    def __init__(self,ticks):self.ticks=ticks

class FirePlan:
    __slots__=('module','actor','seconds','before','pose','epoch','lease','done','committed','ticks_at_impact')
    def __init__(self,module,actor,seconds,lease,ticks_at_impact):
        self.module,self.actor,self.seconds=module,actor,seconds;self.before=module._burning.get(actor)
        self.pose=module._pose(actor);self.epoch=module._epoch;self.lease=lease;self.done=self.committed=False
        self.ticks_at_impact=ticks_at_impact
    def _current(self):
        m=self.module
        return (not self.done and m._active and m._epoch==self.epoch and self.lease.valid()
               and m._live(self.actor,dead=True) and m._pose(self.actor)==self.pose and m._burning.get(self.actor) is self.before)
    def valid(self):
        if not self._current():return False
        factor=self.module._factor(self.actor)
        return self.ticks_at_impact is None or self.ticks_at_impact==ignition_ticks(self.seconds,factor)
    def abort(self):
        if self.done:return
        self.done=True;self.lease.abort()
        if self.module._epoch==self.epoch:self.module._prepared-=1
    def commit(self):
        if not self._current():raise RuntimeError('fire preparation expired')
        m=self.module;ticks=self.ticks_at_impact
        if ticks is None:ticks=ignition_ticks(self.seconds,m._factor(self.actor))
        if ticks and (self.before is None or ticks>self.before.ticks):
            self.lease.commit(m.vitals.clock()+.05);m._burning[self.actor]=_Burn(ticks);self.committed=True
        self.abort()
    async def publish(self):
        if self.committed:await self.module._publish(self.actor)

class FireModule:
    """Living timers/Fire Aspect. Environment ignition and block spread are separate.

    One explicit tick is one native 1/20s simulation step for each due actor.
    Delayed IO never replays missed damage pulses. Fire resistance is supplied by
    the optional effect policy; equipment supplies native burning_time reduction.
    """
    def __init__(self,vitals,*,entities=None,equipment=None,wet=None,burning_time=None,max_burning=1024,max_prepared=64,auto_tick=True):
        if type(max_prepared) is not int or not 1<=max_prepared<=1024:raise ValueError('invalid prepared fire budget')
        for value in (equipment,wet,burning_time):
            if value is not None and not callable(value):raise ValueError('fire providers must be callable')
        self.vitals,self.entities,self.equipment=vitals,entities,equipment;self.wet,self.burning_time=wet,burning_time
        self.queue=DeadlineQueue(self._tick,capacity=max_burning,auto=auto_tick,clock=vitals.clock)
        self.max_prepared=max_prepared;self._prepared=0;self._burning={};self._epoch=0;self._active=False;self.server=None
        self.data=None;self.fluids=None;self._protection=None
    def setup(self,context):
        if self._active or not self.queue.active or not self.vitals._active or self.vitals.server is not context.server:raise ValueError('install matching vitality provider first')
        if getattr(self.vitals,'_fire_service',None) is not None:raise ValueError('fire policy already installed')
        if self.entities is not None and (not self.entities._active or self.entities.server is not context.server):raise ValueError('install matching living entities first')
        self.data=fire_data();self.fluids=fluid_data();self.server=context.server
        self._protection=self.server.registries.index_of('minecraft:enchantment','minecraft:fire_protection')
        self._active=True;self._epoch+=1;self.vitals._fire_service=self;self._context=context
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(self.vitals._context.add_async_cleanup(context.aclose))
        if self.entities is not None:
            context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
            context.add_cleanup(self.entities.observe_removals(self._drop))
        context.on(PlayerLeaveEvent,self.on_reset,priority=-50)
        context.on(PlayerWorldResetEvent,self.on_reset,priority=-50)
        context.on(PlayerDeathEvent,self.on_reset,priority=100)
        context.on(EntityDeathEvent,self.on_entity_death,priority=100)
    def _clear(self):
        if getattr(self.vitals,'_fire_service',None) is self:del self.vitals._fire_service
        self._active=False;self.server=None
    def _live(self,actor,*,dead=False):
        if isinstance(actor,Player):
            state=self.vitals.get(actor)
            return (state is not None and actor.connection.server is self.server and not actor.connection.closing
                    and actor.connection.play_joined and actor.game_mode not in (1,3) and (dead or not state.dead))
        return (isinstance(actor,LivingEntity) and self.entities is not None and self.entities.contains(actor)
                and (dead or not actor.dead) and actor.kind.name not in self.data['immune'])
    @staticmethod
    def _pose(actor):return actor.instance,actor.movement_epoch if isinstance(actor,Player) else actor._owner
    def _factor(self,actor):
        if self.burning_time is not None:value=self.burning_time(actor)
        else:
            value=1.
            if isinstance(actor,Player) and self.equipment is not None:
                equipment=tuple(self.equipment(actor))
                if len(equipment)!=6:raise ValueError('six canonical equipment slots required')
                row=self.data['fire_protection']
                for item in equipment[2:]:
                    if item is None:continue
                    for identity,level in item.enchantments:
                        if identity==self._protection:
                            if level>self.data['fire_protection_max']:raise ValueError('unsupported Fire Protection level')
                            value+=f32(f32(row['base'])+f32((level-1)*f32(row['per_level_above_first'])))
            value=max(0.,min(1024.,value))
        if not math.isfinite(value) or not 0<=value<=1024:raise ValueError('burning_time must be finite in0..1024')
        return value
    def prepare(self,actor,seconds,*,before_armor_wear=False):
        ignition_ticks(seconds)
        if not self._active or not self._live(actor):return None
        factor=self._factor(actor)
        ticks=ignition_ticks(seconds,factor) if before_armor_wear else None
        if self._prepared>=self.max_prepared:raise MemoryError('prepared fire limit reached')
        lease=self.queue.reserve(actor);self._prepared+=1
        return FirePlan(self,actor,seconds,lease,ticks)
    async def ignite(self,actor,seconds):
        plan=self.prepare(actor,seconds)
        if plan is None:return False
        try:plan.commit();await plan.publish();return plan.committed
        finally:plan.abort()
    def remaining_ticks(self,actor):
        record=self._burning.get(actor);return record.ticks if self._active and record is not None else 0
    def is_burning(self,actor):return self.remaining_ticks(actor)>0
    def flags(self,actor):return int(self.is_burning(actor))
    def _drop(self,actor):
        found=self._burning.pop(actor,None);self.queue.discard(actor)
        if not self._burning:self._burning.clear()
        return found is not None
    async def extinguish(self,actor):
        changed=self._drop(actor)
        if changed:await self._publish(actor)
        return changed
    async def on_reset(self,event):
        if not isinstance(event,PlayerWorldResetEvent) or not event.preserve_data:
            await self.extinguish(event.player)
    async def on_entity_death(self,event):await self.extinguish(event.entity)
    def _environment(self,actor):
        if isinstance(actor,LivingEntity):width,height=f32(actor.width),f32(actor.height)
        else:
            motion=getattr(self.server,'_player_motion',None);state=motion._states.get(actor) if motion is not None else None
            solver=motion._solvers[state.pose] if state is not None else None
            width,height=(solver.width,solver.height) if solver is not None else (f32(.6),f32(1.8))
        result=body_fluids(actor.instance,actor.position,width,height,self.fluids)
        return result|1 if self.wet is not None and self.wet(actor) else result
    async def _publish(self,actor):
        if isinstance(actor,Player):
            if not actor.connection.closing:await actor.connection.server.events.emit(PlayerFlagsEvent(actor))
        elif self.entities is not None and self.entities._active and self.entities.contains(actor):
            await self.entities._publish(actor,lambda:(self.entities._metadata(actor,actor.health),))
    async def _tick(self,actor):
        state=self._burning.get(actor)
        if state is None:return
        if not self._active or not self._live(actor):await self.extinguish(actor);return
        environment=self._environment(actor)
        if environment&1:await self.extinguish(actor);return
        pulse=state.ticks%20==0 and not environment&2;state.ticks-=1
        if state.ticks:self.queue.set(actor,self.vitals.clock()+.05)
        else:await self.extinguish(actor);return
        if pulse:
            provider=self.vitals if isinstance(actor,Player) else self.entities
            await provider.damage(actor,1.,damage_type='minecraft:on_fire',
                                  guard=lambda:self._active and self._burning.get(actor) is state and self._live(actor) and not self._environment(actor)&1)
    async def tick(self):return await self.queue.step()
    async def close(self):
        if not self._active:return
        self._active=False;self._epoch+=1;actors=tuple(self._burning);self._burning.clear();self._prepared=0
        await self.queue.close()
        error=None
        for actor in actors:
            try:await self._publish(actor)
            except BaseException as exc:
                if error is None:error=exc
        if error is not None:raise error
