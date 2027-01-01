"""Optional food-relevant player effects with bounded deadline work.

Wire support is not a claim to simulate all 40 native effects. Unsupported
server behaviors are rejected explicitly; more effect policies can be added.
"""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import random

from ..deadlines import DeadlineQueue
from ..events import (EffectApplyEvent, PlayerEffectsEvent, PlayerLeaveEvent, PlayerDeathEvent,
                      PlayerWorldResetEvent, PlayerVitalsEvent, PlayerFlagsEvent, BlocksChangedEvent)
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..protocol.packets.effects import EntityEffect, NamedSound, RemoveEntityEffect
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.vitals import EntityAttributes, UpdateHealth
from .block_interaction import broadcast_changes

_SUPPORTED = frozenset((
    'speed', 'slowness', 'haste', 'mining_fatigue', 'strength', 'instant_health', 'instant_damage',
    'jump_boost', 'nausea', 'regeneration', 'resistance', 'fire_resistance', 'water_breathing',
    'invisibility', 'blindness', 'night_vision', 'hunger', 'weakness', 'poison', 'wither',
    'health_boost', 'absorption', 'saturation', 'glowing', 'levitation', 'luck', 'bad_luck',
    'slow_falling', 'conduit_power', 'dolphins_grace', 'bad_omen', 'hero_of_the_village',
    'darkness', 'trial_omen', 'raid_omen', 'wind_charged', 'weaving', 'oozing', 'infested',
    'breath_of_the_nautilus',
))

# Verified 26.1 attribute IDs: effect_name -> (attr_id, modifier_id, step_per_level, operation)
_ATTR_SPECS = {
    'speed': (22, 'minecraft:effect.speed', 0.2, 2),
    'slowness': (22, 'minecraft:effect.slowness', -0.15, 2),
    'haste': (4, 'minecraft:effect.haste', 0.1, 2),
    'mining_fatigue': (4, 'minecraft:effect.mining_fatigue', -0.1, 2),
    'strength': (2, 'minecraft:effect.strength', 3.0, 0),
    'weakness': (2, 'minecraft:effect.weakness', -4.0, 0),
    'jump_boost': (24, 'minecraft:effect.jump_boost', 1.0, 0),
    'health_boost': (19, 'minecraft:effect.health_boost', 4.0, 0),
    'absorption': (18, 'minecraft:effect.absorption', 4.0, 0),
    'luck': (17, 'minecraft:effect.luck', 1.0, 0),
    'bad_luck': (17, 'minecraft:effect.unluck', -1.0, 0),
}
_ALL_ATTR_IDS = frozenset(spec[0] for spec in _ATTR_SPECS.values())


@dataclass(slots=True)
class _Effect:
    id:int
    amplifier:int
    expires:float
    flags:int
    next_tick:float=math.inf
    hidden:tuple=()


@dataclass(slots=True,eq=False)
class _PlayerEffects:
    entries:dict
    lease:object


class EffectBatch:
    __slots__=('module','player','source','entries','ticket','epoch','delta','done','committed','reason','changed')
    def __init__(self,module,player,source,entries,ticket,delta,reason):
        self.module,self.player,self.source,self.entries=module,player,source,entries
        self.ticket,self.epoch,self.delta=ticket,module._epoch,delta
        self.done=self.committed=False;self.reason=reason
        self.changed=entries!=(source.entries if source is not None else {})
    def valid(self):
        module=self.module
        return (not self.done and module._active and module._epoch==self.epoch and module._live(self.player) and
                module._players.get(self.player) is self.source and (self.ticket is None or self.ticket.valid()))
    def abort(self):
        if self.done:return
        self.done=True
        if self.ticket is not None:self.ticket.abort()
        if self.module._epoch==self.epoch:
            self.module._prepared-=1;self.module._reserved-=max(0,self.delta)
    def commit(self):
        if not self.valid():raise RuntimeError('effect preparation expired')
        module=self.module;old=self.source.entries if self.source is not None else {}
        if not self.changed:
            self.abort();return
        state=module.vitals.get(self.player)
        before,after=old.get(module.ids['absorption']),self.entries.get(module.ids['absorption'])
        if before is not after:
            if after is None and before is not None:state.absorption=0.
            elif after is not None:
                maximum=4.*(after.amplifier+1)
                state.absorption=min(state.absorption,maximum) if self.reason=='expire' else max(state.absorption,maximum)
        hb_id=module.ids['health_boost']
        hb_before,hb_after=old.get(hb_id),self.entries.get(hb_id)
        if hb_before is not hb_after:
            bonus=4.*(hb_after.amplifier+1) if hb_after is not None else 0.
            state.max_health=module.vitals.default_max_health+bonus
            if state.health>state.max_health:state.health=state.max_health
        module._used+=len(self.entries)-len(old);state.revision+=1
        if self.entries:
            module._players[self.player]=_PlayerEffects(self.entries,self.ticket)
            deadline=module._deadline(self.player,self.entries)
            if math.isfinite(deadline):module.queue.set(self.player,deadline)
            else:module.queue.discard(self.player)
        else:
            module._players.pop(self.player,None);module.queue.discard(self.player)
        if self.player in module._repairs:module.queue.set(self.player,module.vitals.clock()+.05)
        if self.source is not None:self.source.lease.abort()
        self.committed=True;self.done=True;module._prepared-=1;module._reserved-=max(0,self.delta)
        module._committed(self.player)
    async def publish(self):
        if self.committed:await self.module._publish(self.player,self.source,self.entries)


class StatusEffectsModule:
    """Food/stew effects, resistance/fire immunity, absorption and server pulses.

    Health/food pulses run only when they can change state. Hunger supplies a
    continuous rate to the optional metabolic policy through PlayerEffectsEvent.
    Layered effects keep a bounded weaker/longer envelope, using absolute expiry.
    """
    def __init__(self,vitals,*,max_players=1024,max_effects=4096,max_prepared=64,auto_tick=True):
        if type(max_players) is not int or not 1<=max_players<=4096:raise ValueError('max_players must be 1..4096')
        if type(max_effects) is not int or not 1<=max_effects<=16384:raise ValueError('max_effects must be 1..16384')
        if type(max_prepared) is not int or not 1<=max_prepared<=1024:raise ValueError('invalid prepared effect budget')
        self.vitals,self.max_effects,self.max_prepared=vitals,max_effects,max_prepared
        self.queue=DeadlineQueue(self._tick,capacity=max_players,auto=auto_tick,clock=vitals.clock)
        self._players={};self._active=False;self._epoch=0;self._used=self._reserved=self._prepared=0
        self._observers=[]
        self._repairs=set()
        self.server=None;self._context=None;self.data=None;self.ids=None;self.names=None

    def setup(self,context):
        parent=self.vitals._context
        if self._active or not self.vitals._active or parent is None or parent.server is not context.server:
            raise ValueError('install vitality provider first')
        if getattr(self.vitals,'_effect_service',None) is not None:raise ValueError('vitality provider already has effects')
        if not self.queue.active:raise ValueError('create a new closed effect policy instance')
        self.data=json.loads((Path(__file__).parents[1]/'data/effects.json').read_text(encoding='utf-8'))
        self.ids=self.data['ids'];self.names={value:name for name,value in self.ids.items()}
        self._active=True;self.server=context.server;self._context=context;self._epoch+=1;self.vitals._effect_service=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.vitals.add_damage_modifier(self.modify_damage))
        context.add_cleanup(self.vitals.add_absorption_limit(self.absorption_limit))
        context.add_cleanup(self.vitals.observe_damage_commits(self.on_damage))
        context.on(PlayerLeaveEvent,self.on_leave,priority=-50)
        context.on(PlayerDeathEvent,self._on_death_triggers,priority=-90)
        context.on(PlayerDeathEvent,self.on_reset,priority=-80)
        context.on(PlayerWorldResetEvent,self.on_reset,priority=-80)
        context.on(PlayerVitalsEvent,self.on_vitals)

    def _clear(self):
        if getattr(self.vitals,'_effect_service',None) is self:del self.vitals._effect_service
        self._active=False;self.server=None

    def observe_commits(self,callback):
        """A synchronous derived-state observer; failures are logged after commit."""
        entry=lambda player:callback(player);self._observers.append(entry)
        def remove():
            if entry in self._observers:self._observers.remove(entry)
        return remove

    def _committed(self,player):
        for callback in tuple(self._observers):
            try:callback(player)
            except Exception:
                from ..log import get_logger
                get_logger('effects').exception('Effect commit observer failed')

    def _live(self,player):return self._active and self.vitals.can_act(player)

    def _identity(self,effect):
        if isinstance(effect,str):
            key=effect.removeprefix('minecraft:')
            if key=='unluck':key='bad_luck'
            identity=self.ids.get(key)
        else:
            identity=effect
        if type(identity) is not int or self.names.get(identity) not in _SUPPORTED:
            raise ValueError('server behavior for this effect is not implemented')
        return identity

    def flags(self,player):
        """Return shared entity metadata flags contributed by invisibility/glowing."""
        if not self._active:return 0
        return (0x20 if self.level(player,'invisibility')>0 else 0)|(0x40 if self.level(player,'glowing')>0 else 0)

    def _attr_bases(self):
        return {
            22: 0.1,
            4: 4.0,
            2: 1.0,
            24: 3.0,
            19: self.vitals.default_max_health,
            18: 0.0,
            17: 0.0,
        }

    def attribute_packet(self,player,entries=None,*,only_attrs=None):
        """Build EntityAttributes reflecting attribute-modifying status effects."""
        if not self._active:return None
        if entries is None:
            st=self._players.get(player)
            entries=st.entries if st is not None else {}
        now=self.vitals.clock()
        by_attr={}
        for identity,entry in entries.items():
            name=self.names.get(identity)
            spec=_ATTR_SPECS.get(name)
            if spec is None:continue
            level=0
            if entry.expires>now:level=entry.amplifier+1
            else:
                for amp,end,_ in entry.hidden:
                    if end>now:level=amp+1;break
            if level<=0:continue
            attr_id,mod_id,step,op=spec
            by_attr.setdefault(attr_id,[]).append((mod_id,step*level,op))
        bases=self._attr_bases()
        target_ids=sorted(only_attrs) if only_attrs is not None else sorted(by_attr)
        if not target_ids:return None
        rows=tuple((aid,bases[aid],tuple(by_attr.get(aid,()))) for aid in target_ids)
        return EntityAttributes(player.entity_id,rows)

    def get(self,player,effect):
        identity=self._identity(effect);state=self._players.get(player)
        entry=state.entries.get(identity) if state is not None else None
        return entry if entry is not None and entry.expires>self.vitals.clock() else None

    def level(self,player,effect):
        identity=self._identity(effect);state=self._players.get(player)
        entry=state.entries.get(identity) if state is not None else None;now=self.vitals.clock()
        if entry is None:return 0
        if entry.expires>now:return entry.amplifier+1
        for amplifier,end,flags in entry.hidden:
            if end>now:return amplifier+1
        return 0

    def hunger_rate(self,player):return .1*self.level(player,'hunger')
    def hunger_layers(self,player):
        state=self._players.get(player);entry=state.entries.get(self.ids['hunger']) if state is not None else None
        if entry is None:return ()
        return tuple((.1*(amplifier+1),end) for amplifier,end,flags in
                     ((entry.amplifier,entry.expires,entry.flags),*entry.hidden))
    def attack_bonus(self,player):return 3.*self.level(player,'strength')-4.*self.level(player,'weakness')

    def modify_damage(self,player,amount,kind):
        if not self._active:return amount
        tags=self.data['damage_tags']
        if kind in tags['is_fire'] and self.level(player,'fire_resistance'):return 0.
        if kind not in tags['bypasses_effects'] and kind not in tags['bypasses_resistance']:
            amount*=max(0.,1.-.2*self.level(player,'resistance'))
        return amount

    def absorption_limit(self,player):
        state=self._players.get(player)
        entry=state.entries.get(self.ids['absorption']) if state is not None else None
        if entry is None or entry.expires>self.vitals.clock():return 1024.
        return 4.*self.level(player,'absorption')

    def _period(self,entry):
        name=self.names[entry.id]
        if name=='regeneration':return max(1,50>>entry.amplifier)
        if name=='poison':return max(1,25>>entry.amplifier)
        if name=='wither':return max(1,40>>entry.amplifier)
        if name=='saturation':return 1
        if name=='absorption':return 1
        if name in ('instant_health','instant_damage'):return 20
        return None

    def _needs_pulse(self,player,entry):
        state=self.vitals.get(player);name=self.names[entry.id]
        if not self._live(player):return False
        if name=='regeneration':return state.health<state.max_health
        if name=='saturation':return player.game_mode in (0,2) and (state.food<20 or state.saturation<20)
        if name=='poison':return player.game_mode in (0,2) and state.health>1 and not state.invulnerable
        if name=='wither':return player.game_mode in (0,2) and not state.invulnerable
        if name=='absorption':return state.absorption<=0
        if name in ('instant_health','instant_damage'):return not math.isinf(entry.expires) and (entry.expires-self.vitals.clock())>0.06
        return False

    def _next_pulse(self,entry):
        period=self._period(entry)
        if period is None:return math.inf
        if math.isinf(entry.expires):return self.vitals.clock()+period*.05
        remaining=max(1,math.ceil((entry.expires-self.vitals.clock())*20-1e-6))
        return self.vitals.clock()+((remaining%period)+1)*.05

    def _deadline(self,player,entries):
        deadline=self.vitals.clock()+.05 if player in self._repairs else math.inf
        for entry in entries.values():
            if self._needs_pulse(player,entry):
                if not math.isfinite(entry.next_tick):entry.next_tick=self._next_pulse(entry)
                deadline=min(deadline,entry.next_tick)
            else:entry.next_tick=math.inf
            deadline=min(deadline,entry.expires)
        return deadline

    def _merge(self,old,identity,amplifier,expires,flags):
        layers={}
        if old is not None:
            for amp,end,bits in ((old.amplifier,old.expires,old.flags),*old.hidden):
                if end>self.vitals.clock():layers[amp]=(end,bits)
        previous=layers.get(amplifier)
        if previous is None or expires>=previous[0]:layers[amplifier]=(expires,flags)
        envelope=[];longest=-math.inf
        for amp,(end,bits) in sorted(layers.items(),reverse=True):
            if end>longest:envelope.append((amp,end,bits));longest=end
        if len(envelope)>8:raise MemoryError('hidden effect layer limit reached')
        amp,end,bits=envelope[0];hidden=tuple(envelope[1:])
        if old is not None and (old.amplifier,old.expires,old.flags,old.hidden)==(amp,end,bits,hidden):return old
        return _Effect(identity,amp,end,bits,math.inf,hidden)

    async def prepare(self,player,additions=(),*,remove=(),clear=False,reason='apply'):
        if not self._live(player):return None
        if self._prepared>=self.max_prepared:raise MemoryError('prepared effect limit reached')
        source=self._players.get(player);entries=dict(source.entries) if source is not None else {};epoch=self._epoch
        self._prepared+=1;ticket=None;delta=0;success=False
        try:
            if clear:entries.clear()
            for count,effect in enumerate(remove,1):
                if count>40:raise ValueError('effect removal batch limit reached')
                entries.pop(self._identity(effect),None)
            for count,(effect,amplifier,duration,flags) in enumerate(additions,1):
                if count>40:raise ValueError('effect batch limit reached')
                identity=self._identity(effect)
                if (type(amplifier) is not int or not 0<=amplifier<=255 or type(duration) is not int or
                    duration not in (-1,0) and not 1<=duration<=0x7fffffff or type(flags) is not int or not 0<=flags<=15):
                    raise ValueError('invalid effect values')
                if duration==0:continue
                if self.server.events.has(EffectApplyEvent):
                    event=await self.server.events.emit(EffectApplyEvent(player,self.names[identity],amplifier,duration,flags))
                    if event.cancelled:continue
                    if (event.effect,event.amplifier,event.duration,event.flags)!=(self.names[identity],amplifier,duration,flags):
                        raise ValueError('effect event can cancel; use an explicit new apply request to replace values')
                if not self._live(player) or self._epoch!=epoch or self._players.get(player) is not source:return None
                expires=math.inf if duration==-1 else self.vitals.clock()+duration*.05
                entries[identity]=self._merge(entries.get(identity),identity,amplifier,expires,flags)
            if not self._live(player) or self._players.get(player) is not source:return None
            delta=len(entries)-(len(source.entries) if source is not None else 0)
            if self._used+self._reserved+max(0,delta)>self.max_effects:raise MemoryError('active effect limit reached')
            self._deadline(player,entries)
            if entries:ticket=self.queue.reserve(player)
            self._reserved+=max(0,delta);success=True
            return EffectBatch(self,player,source,entries,ticket,delta,reason)
        finally:
            if not success and self._epoch==epoch:
                self._prepared-=1
                if ticket is not None:ticket.abort()

    async def try_update(self,player,additions,*,remove=(),clear=False):
        """Apply an optional gameplay batch without failing the caller on capacity refusal."""
        world=player.instance
        try:
            batch=await self.prepare(player,additions,remove=remove,clear=clear)
        except MemoryError:
            return False
        if batch is None:return False
        try:
            if player.instance is not world or not batch.valid():return False
            batch.commit()
            await batch.publish()
            return batch.changed
        finally:batch.abort()

    async def apply(self,player,effect,amplifier=0,duration=200,flags=6):
        batch=await self.prepare(player,((effect,amplifier,duration,flags),))
        if batch is None:return False
        try:
            if not batch.valid():return False
            batch.commit();await batch.publish();return batch.changed
        finally:batch.abort()

    async def remove(self,player,effect=None):
        batch=await self.prepare(player,remove=() if effect is None else (effect,),clear=effect is None)
        if batch is None:return False
        try:
            if not batch.valid():return False
            batch.commit();await batch.publish();return batch.changed
        finally:batch.abort()

    def packets(self,player):
        if not self._active:return ()
        state=self._players.get(player);packets=[];now=self.vitals.clock()
        for entry in state.entries.values() if state is not None else ():
            for amplifier,end,flags in ((entry.amplifier,entry.expires,entry.flags),*entry.hidden):
                if end<=now:continue
                duration=-1 if math.isinf(end) else max(1,math.ceil((end-now)*20-1e-6))
                packets.append(EntityEffect(player.entity_id,entry.id,amplifier,duration,flags));break
        health=self.vitals.get(player)
        if health is not None and health.absorption>0:
            packets.append(EntityMetadata(player.entity_id,((self.data['absorption_key'],3,min(health.absorption,self.absorption_limit(player))),)))
        return tuple(packets)

    async def sync(self,player):
        """Repair an interrupted publication from the current authoritative set."""
        for _ in range(4):
            if not self._active or not self.vitals._live(player,self.vitals.get(player)):return False
            state=self._players.get(player)
            entries=state.entries if state is not None else {}
            active={entry.id for entry in entries.values() if self.level(player,entry.id)}
            packets=tuple(RemoveEntityEffect(player.entity_id,self.ids[name]) for name in sorted(_SUPPORTED) if self.ids[name] not in active)
            attr_pkt=self.attribute_packet(player,entries,only_attrs=_ALL_ATTR_IDS)
            extra=(attr_pkt,) if attr_pkt is not None else ()
            for packet in packets+self.packets(player)+extra:
                if not self._active or self._players.get(player) is not state:break
                await self.vitals._entity(player,(packet,))
            else:
                if self._active and self._players.get(player) is state:
                    self._repairs.discard(player)
                    if state is not None:self._schedule(player,state)
                    else:self.queue.discard(player)
                    return True
        if self._active and not player.connection.closing:
            # The deadline itself owns the bounded actor key, including when
            # a clear left no live effects. Retry once the application settles.
            self.queue.set(player,self.vitals.clock()+.05);self._repairs.add(player)
        return False

    async def _publish(self,player,source,entries):
        if not self._active:return
        def current():
            state=self._players.get(player)
            return self._active and (state.entries is entries if state is not None else not entries)
        if player in self._repairs or not current():await self.sync(player);return
        old=source.entries if source is not None else {};packets=[];now=self.vitals.clock()
        changed_attrs=set()
        for identity in old.keys()-entries.keys():
            packets.append(RemoveEntityEffect(player.entity_id,identity))
            spec=_ATTR_SPECS.get(self.names.get(identity))
            if spec is not None:changed_attrs.add(spec[0])
        instant_hits=[]
        for identity,entry in entries.items():
            previous=old.get(identity)
            if previous is not None and (previous.amplifier,previous.expires,previous.flags)==(entry.amplifier,entry.expires,entry.flags):continue
            name=self.names.get(identity)
            spec=_ATTR_SPECS.get(name)
            if spec is not None:changed_attrs.add(spec[0])
            if name in ('instant_health','instant_damage'):
                instant_hits.append((name,identity,entry))
                if not math.isinf(entry.expires) and (entry.expires-now)<=0.06:
                    continue
            duration=-1 if math.isinf(entry.expires) else max(1,math.ceil((entry.expires-now)*20-1e-6))
            packets.append(EntityEffect(player.entity_id,identity,entry.amplifier,duration,entry.flags))
        for packet in packets:
            if not current():await self.sync(player);return
            await self.vitals._entity(player,(packet,))
        if changed_attrs:
            attr_pkt=self.attribute_packet(player,entries,only_attrs=changed_attrs)
            if attr_pkt is not None:await self.vitals._send(player,attr_pkt)
        if not current():await self.sync(player);return
        if not self._active:return
        state=self.vitals.get(player)
        if state is not None:
            if self.ids['health_boost'] in (old.keys()^entries.keys()) or old.get(self.ids['health_boost']) is not entries.get(self.ids['health_boost']):
                await self.vitals._send(player,UpdateHealth(state.health,state.food,state.saturation))
            await self.vitals._absorption(player,state)
        if (bool(old.get(self.ids['invisibility']))!=bool(entries.get(self.ids['invisibility']))
                or bool(old.get(self.ids['glowing']))!=bool(entries.get(self.ids['glowing']))):
            if self.server is not None and not player.connection.closing:
                await self.server.events.emit(PlayerFlagsEvent(player))
        for name,identity,entry in instant_hits:
            if not self._active or not self.vitals.can_act(player):break
            if name=='instant_health':
                await self.vitals.heal(player,float(4<<min(entry.amplifier,10)))
            else:
                await self.vitals.damage(player,float(6<<min(entry.amplifier,10)),damage_type='minecraft:magic')
            if not math.isinf(entry.expires) and (entry.expires-now)<=0.06:
                st=self._players.get(player)
                if st is not None and st.entries is entries and entries.get(identity) is entry:
                    entries.pop(identity,None)
                    self._used-=1
                    if not entries:
                        self._players.pop(player,None);st.lease.abort();self.queue.discard(player)
                    self._committed(player)
        if self.server is not None and self.server.events.has(PlayerEffectsEvent):await self.server.events.emit(PlayerEffectsEvent(player))

    def _current(self,player,state,entry):
        return self._live(player) and self._players.get(player) is state and state.entries.get(entry.id) is entry and entry.expires>self.vitals.clock()

    async def _tick(self,player):
        if player in self._repairs:
            self._repairs.discard(player)
            if not await self.sync(player):return
        state=self._players.get(player)
        if state is None or not self._live(player):return
        now=self.vitals.clock();expired=any(entry.expires<=now for entry in state.entries.values())
        if expired:
            entries={}
            for identity,entry in state.entries.items():
                if entry.expires>now:entries[identity]=entry;continue
                layers=[layer for layer in entry.hidden if layer[1]>now]
                if layers:
                    amp,end,flags=layers[0];entries[identity]=_Effect(identity,amp,end,flags,math.inf,tuple(layers[1:]))
            # Expiry cannot increase the visible effect count and needs no
            # cancellable apply hook; a restored weaker effect is authoritative.
            self._prepared+=1;self._deadline(player,entries)
            ticket=self.queue.reserve(player) if entries else None
            batch=EffectBatch(self,player,state,entries,ticket,len(entries)-len(state.entries),'expire')
            try:batch.commit();await batch.publish()
            finally:batch.abort()
            state=self._players.get(player)
            if state is None:return
        for entry in tuple(state.entries.values()):
            if not self._current(player,state,entry):break
            if entry.next_tick>now or not self._needs_pulse(player,entry):continue
            name=self.names[entry.id];guard=lambda:self._current(player,state,entry)
            entry.next_tick=now+self._period(entry)*.05
            if name=='regeneration':await self.vitals.heal(player,1.,guard=guard)
            elif name in ('poison','wither'):
                await self.vitals.damage(player,1.,damage_type='minecraft:magic' if name=='poison' else 'minecraft:wither',
                    guard=lambda:guard() and (name!='poison' or self.vitals.get(player).health>1))
            elif name=='saturation':
                health=self.vitals.get(player);amount=entry.amplifier+1
                food=min(20,health.food+amount);saturation=min(float(food),health.saturation+2.*amount)
                if guard():await self.vitals.set_food(player,food,saturation)
            elif name=='absorption':await self.remove(player,'absorption')
            elif name=='instant_health':await self.vitals.heal(player,float(4<<min(entry.amplifier,10)),guard=guard)
            elif name=='instant_damage':await self.vitals.damage(player,float(6<<min(entry.amplifier,10)),damage_type='minecraft:magic',guard=guard)
        if self._players.get(player) is state:self._schedule(player,state)

    def _schedule(self,player,state):
        deadline=self._deadline(player,state.entries)
        if math.isfinite(deadline):self.queue.set(player,deadline)
        else:self.queue.discard(player)

    def on_vitals(self,event):
        state=self._players.get(event.player)
        if state is not None and self._live(event.player):self._schedule(event.player,state)

    def on_damage(self,player,kind,attacker,amount):
        state=self._players.get(player)
        if state is not None and self._live(player):self._schedule(player,state)
        if self._active and self.server is not None and self.level(player,'infested')>0 and random.random()<0.1:
            inst=player.instance
            entities=self.server.service('entities')
            activators=self.server.service('mob_activators')
            if inst is not None and entities is not None and entities._active:
                pos=player.position
                count=random.randint(1,2)
                spawned=False
                for _ in range(count):
                    try:
                        mob=entities.create(inst,'silverfish',(pos[0]+(random.random()-.5),pos[1],pos[2]+(random.random()-.5)))
                    except (MemoryError,ValueError):
                        break
                    if activators is not None:activators.activate(mob)
                    spawned=True
                if spawned:
                    import asyncio
                    try:
                        asyncio.get_running_loop().create_task(entities.refresh(instance=inst),name='infested-spawn')
                    except RuntimeError:
                        pass

    async def _on_death_triggers(self,event):
        if not self._active or self.server is None:return
        player=event.player
        inst=player.instance
        if inst is None:return
        entities=self.server.service('entities')
        activators=self.server.service('mob_activators')
        pos=player.position
        if self.level(player,'oozing')>0 and entities is not None and entities._active:
            spawned=False
            for _ in range(2):
                try:
                    mob=entities.create(inst,'slime',(pos[0]+(random.random()-.5),pos[1],pos[2]+(random.random()-.5)))
                except (MemoryError,ValueError):
                    break
                if activators is not None:activators.activate(mob)
                spawned=True
            if spawned:await entities.refresh(instance=inst)
        if self.level(player,'weaving')>0 and world_game_rule(inst,'mob_griefing',True):
            idata=interaction_data()
            cobweb=idata.by_name.get('cobweb')
            if cobweb is not None:
                bx,by,bz=math.floor(pos[0]),math.floor(pos[1]),math.floor(pos[2])
                e=inst.encoder
                changes,previous={},{}
                for dx,dy,dz in ((0,0,0),(1,0,0),(-1,0,0),(0,0,1),(0,0,-1)):
                    if len(changes)>=3:break
                    cx,cy,cz=bx+dx,by+dy,bz+dz
                    if abs(cx)<30_000_000 and abs(cz)<30_000_000 and e.min_y<=cy<e.min_y+e.height:
                        if inst.get_block(cx,cy,cz)==0:
                            changes[(cx,cy,cz)]=cobweb.default;previous[(cx,cy,cz)]=0
                if changes and inst.set_blocks(((*p,s,False) for p,s in changes.items()),expected=previous):
                    if self.server.events.has(BlocksChangedEvent):
                        await self.server.events.emit(BlocksChangedEvent(inst,tuple((p,0,s) for p,s in changes.items())))
                    await broadcast_changes(inst,changes,previous=previous)
        if self.level(player,'wind_charged')>0:
            pkt=NamedSound('minecraft:entity.wind_charge.wind_burst',7,pos,1.,1.,0)
            for peer in tuple(inst.players):
                if peer.instance is inst and peer.connection.play_joined and not peer.connection.closing:
                    await self.vitals._send(peer,pkt)
            motion=self.server.service('living_physics')
            if motion is not None and entities is not None and entities._active:
                for ent in tuple(entities.entities):
                    if ent.instance is inst and not ent.dead and math.dist(ent.position,pos)<=4.0:
                        if motion.tracked(ent):
                            dx,dz=ent.position[0]-pos[0],ent.position[2]-pos[2]
                            if dx==0 and dz==0:dx=0.1
                            motion.knockback(ent,(dx,dz),strength=0.8)

    def _drop(self,player):
        self._repairs.discard(player)
        state=self._players.pop(player,None)
        if state is not None:self._used-=len(state.entries);state.lease.abort()
        self.queue.discard(player)
        health=self.vitals.get(player)
        if health is not None and state is not None:
            changed=False
            if self.ids['absorption'] in state.entries:
                health.absorption=0.;changed=True
            if self.ids['health_boost'] in state.entries:
                health.max_health=self.vitals.default_max_health
                if health.health>health.max_health:health.health=health.max_health
                changed=True
            if changed:health.revision+=1
        if state is not None:self._committed(player)
        return state

    def on_leave(self,event):self._drop(event.player)

    async def on_reset(self,event):
        if isinstance(event,PlayerWorldResetEvent) and event.preserve_data:
            for packet in self.packets(event.player):
                await self.vitals._send(event.player,packet)
            attr_pkt=self.attribute_packet(event.player)
            if attr_pkt is not None:
                await self.vitals._send(event.player,attr_pkt)
            return
        state=self._drop(event.player)
        if state is None:return
        await self._publish(event.player,state,{})

    async def close(self):
        self._active=False;self._epoch+=1;await self.queue.close()
        for player,state in tuple(self._players.items()):
            self._drop(player)
            if player.connection.closing:continue
            packets=tuple(RemoveEntityEffect(player.entity_id,identity) for identity in state.entries)
            if packets:await self.vitals._entity(player,packets)
            reset_attrs=tuple(sorted({
                _ATTR_SPECS[self.names[eid]][0]
                for eid in state.entries if self.names.get(eid) in _ATTR_SPECS
            }))
            if reset_attrs:
                bases=self._attr_bases()
                await self.vitals._send(player,EntityAttributes(player.entity_id,tuple((aid,bases[aid],()) for aid in reset_attrs)))
            if self.ids['invisibility'] in state.entries or self.ids['glowing'] in state.entries:
                if self.server is not None:
                    await self.server.events.emit(PlayerFlagsEvent(player))
            health=self.vitals.get(player)
            if health is not None:await self.vitals._absorption(player,health)
        self._players.clear();self._used=self._reserved=self._prepared=0;self._observers.clear();self._repairs.clear()
