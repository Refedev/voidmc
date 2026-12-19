"""Optional event-driven player health/death/respawn. No periodic simulation."""
import asyncio
from contextvars import ContextVar
import json
import math
from pathlib import Path
import time
from weakref import WeakValueDictionary

from ..deadlines import DeadlineQueue
from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PacketReceiveEvent,PlayerWorldResetEvent,
    PlayerEntityEvent,PlayerVitalsEvent,PlayerDamageEvent,PlayerHealEvent,PlayerDeathEvent,
    PlayerRespawnEvent,PlayerRespawnedEvent,ItemPickupEvent)
from ..game_data import game_data
from ..player import Player
from ..protocol import nbt
from ..protocol.state import State
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.protocol_extra import EnterCombatEvent,EndCombatEvent
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.vitals import (ClientCommand,UpdateHealth,SetExperience,EntityAttributes,
    ServerDifficulty,SetSpawnPosition,DamageEvent,HurtAnimation,DeathCombatEvent,EntityStatus,Attack)
from ..protocol.packets.play import (SetPlayerPosition,SetPlayerPositionAndRotation,SetPlayerRotation,SetPlayerOnGround)
from ..protocol.packets.gameplay import (PlayerDigging,UseItemOn,UseItem,SetCreativeSlot,SelectHotbar,
    ContainerClick,PickBlock,PickEntity,EntityInteract,ClientAbilities,PlayerInput,PlayerAction,SwingArm,BlockAck)

_ACTIONS=(Attack,PlayerDigging,UseItemOn,UseItem,SetCreativeSlot,SelectHotbar,ContainerClick,
    PickBlock,PickEntity,EntityInteract,ClientAbilities,PlayerInput,PlayerAction,SwingArm,SetPlayerPosition,
    SetPlayerPositionAndRotation,SetPlayerRotation,SetPlayerOnGround)
_NEVER=-math.inf
_XP_WRITER=ContextVar('player_experience_writer',default=None)


class _Combat:
    """26.1 CombatTracker timing only. Never retain attackers or a damage log."""
    __slots__=('start','last','entered')

    def __init__(self,tick):
        self.start=self.last=tick
        self.entered=False

    def deadline(self,joined):
        # LivingEntity rechecks every 20 ticks, strictly AFTER 300 ticks.
        return joined+(self.last//20+16)


class Vitals:
    """Inspect via get(); mutate using the module's validated APIs."""
    __slots__=('health','max_health','food','saturation','progress','level','experience',
        'dead','respawning','death_location','death_message','revision','busy','healing','idle','immune_until','last_damage','invulnerable',
        'absorption','sent_absorption','_joined','_combat')
    def __init__(self,max_health,joined=0.):
        self._joined=joined;self._combat=None
        self.health=self.max_health=max_health;self.food=20;self.saturation=5.
        self.progress=0.;self.level=self.experience=0
        self.dead=self.respawning=self.busy=self.healing=self.invulnerable=False
        self.death_location=self.death_message=None;self.revision=0;self.idle=None
        self.immune_until=_NEVER;self.last_damage=0.
        self.absorption=self.sent_absorption=0.

    @property
    def in_combat(self):
        return self._combat is not None and not self.dead

    def _tick(self,now):
        return int((now-self._joined)*20+1e-7)


class VitalsModule:
    def __init__(self,*,max_health=20.,hurt_interval=.5,difficulty=2,write_timeout=.25,clock=time.monotonic,auto_combat=True):
        if not math.isfinite(max_health) or not 0<max_health<=1024:raise ValueError('max_health must be finite, in (0,1024]')
        if not math.isfinite(hurt_interval) or not 0<=hurt_interval<=10:raise ValueError('hurt_interval must be 0..10')
        if type(difficulty) is not int or not 0<=difficulty<=3:raise ValueError('difficulty must be 0..3')
        if not math.isfinite(write_timeout) or write_timeout<=0:raise ValueError('positive write timeout required')
        self.default_max_health=max_health;self.hurt_interval=hurt_interval;self.difficulty=difficulty
        self.write_timeout,self.clock=write_timeout,clock
        self._states={};self._by_id={};self._jobs={};self._context=None;self._active=False;self._epoch=0
        self.server=None;self._data=None;self._totem_id=-1
        self._combat_queue=None;self._auto_combat=auto_combat

    def setup(self,context):
        if self._active or getattr(context.server,'_vitals_handles',()):
            raise ValueError('only one vitality service may be installed')
        # A removable marker avoids parallel authoritative health owners.
        handles=getattr(context.server,'_vitals_handles',None)
        if handles is None:handles=context.server._vitals_handles=[]
        handles.append(context);context.add_cleanup(lambda:handles.remove(context))
        self.server=context.server;self._context=context;self._active=True;self._epoch+=1
        context.add_cleanup(self._clear)
        self._data=json.loads((Path(__file__).parents[1]/'data/vitals.json').read_text(encoding='utf-8'))
        self._totem_id=game_data().item_id('totem_of_undying')
        context.add_async_cleanup(self.close)
        context.add_action_guard(self.can_act)
        context.on(PlayerJoinEvent,self.on_join,priority=-10)
        context.on(PlayerLeaveEvent,self.on_leave,priority=-10)
        context.on(PacketReceiveEvent,self.on_packet,priority=-100)
        context.on(ItemPickupEvent,self.on_pickup,priority=-100)
        context.on(PlayerWorldResetEvent,self.on_world_reset,priority=-100)

    def _clear(self):
        self._active=False;self._states.clear();self._by_id.clear();self.server=None

    def get(self,player):return self._states.get(player)
    def status(self,player):
        state=self._states.get(player)
        return (state.health,state.dead) if state is not None and self._active else (20.,False)
    def can_act(self,player):
        state=self._states.get(player)
        return (self._live(player,state) and not state.dead and not state.respawning)
    def _live(self,player,state):
        return (self._active and state is not None and self._states.get(player) is state and
                player.connection.play_joined and not player.connection.closing)

    async def _send(self,player,packet):
        if player.connection.closing:return False
        try:
            await asyncio.wait_for(player.connection.send(packet),self.write_timeout)
            return not player.connection.closing
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await player.connection.close();return False

    async def _notify(self,player):
        if self.server is not None and self.server.events.has(PlayerVitalsEvent):
            await self.server.events.emit(PlayerVitalsEvent(player,self.write_timeout))

    async def _health(self,player,state,*,force_absorption=False):
        await self._send(player,UpdateHealth(state.health,state.food,state.saturation))
        if state.absorption!=state.sent_absorption or (force_absorption and state.absorption>0):
            await self._absorption(player,state,force=force_absorption)
        await self._notify(player)

    async def _absorption(self,player,state,*,force=False):
        value=state.absorption
        if value!=state.sent_absorption or (force and value>0):
            await self._entity(player,(EntityMetadata(player.entity_id,((self._data['absorption_key'],3,value),)),))
            if self._live(player,state) and state.absorption==value:state.sent_absorption=value

    def add_damage_modifier(self,callback,*,priority=0):
        """Optional synchronous final amount policy; unsubscribe on module close.

        Called after cancellable events and source guards, before health and
        absorption commit. A modifier must not mutate the victim's state.
        """
        if not callable(callback):raise TypeError('damage modifier must be callable')
        if type(priority) is not int:raise TypeError('damage modifier priority must be an integer')
        modifiers=getattr(self,'_damage_modifiers',None)
        if modifiers is None:modifiers=self._damage_modifiers=[]
        entry=(priority,object(),callback)
        modifiers.append(entry);modifiers.sort(key=lambda row:row[0])
        def remove():
            if entry in modifiers:modifiers.remove(entry)
            if not modifiers and getattr(self,'_damage_modifiers',None) is modifiers:del self._damage_modifiers
        return remove

    def observe_damage_commits(self,callback):
        """Synchronous statistics/derived-state hook, after health commit."""
        observers=getattr(self,'_damage_observers',None)
        if observers is None:observers=self._damage_observers=[]
        entry=lambda player,kind,attacker,amount:callback(player,kind,attacker,amount);observers.append(entry)
        def remove():
            if entry in observers:observers.remove(entry)
            if not observers and getattr(self,'_damage_observers',None) is observers:del self._damage_observers
        return remove

    def add_absorption_limit(self,callback):
        """Optional final cap for a shield whose policy deadline may have passed."""
        limits=getattr(self,'_absorption_limits',None)
        if limits is None:limits=self._absorption_limits=[]
        entry=lambda player:callback(player);limits.append(entry)
        def remove():
            if entry in limits:limits.remove(entry)
            if not limits and getattr(self,'_absorption_limits',None) is limits:del self._absorption_limits
        return remove

    async def _entity(self,player,packets):
        for packet in packets:
            if not await self._send(player,packet):break
        if self.server is not None and self.server.events.has(PlayerEntityEvent):
            await self.server.events.emit(PlayerEntityEvent(player,tuple(packets),self.write_timeout))

    def _attributes(self,player,state):
        return EntityAttributes(player.entity_id,((self._data['attributes']['generic.max_health'],state.max_health,()),))

    async def on_join(self,event):
        player=event.player
        if not self._active or not player.connection.play_joined:return
        if player in self._states:return
        state=self._states[player]=Vitals(self.default_max_health,self.clock());self._by_id[player.entity_id]=player
        await self._send(player,ServerDifficulty(self.difficulty))
        await self._send(player,self._attributes(player,state))
        await self._spawn_position(player)
        await self._experience(player)
        await self._health(player,state)

    async def refresh(self):
        if not self._active:return
        for instance in tuple(self.server.instances.values()):
            for player in tuple(instance.players):
                if player in self._states:await self.sync(player)
                else:await self.on_join(PlayerJoinEvent(player))

    def _record_combat(self,player,state,attacker):
        """Commit before IO. New damage rechecks the timeout even between polls."""
        combat=state._combat
        if combat is None and attacker is None:return None
        tick=state._tick(self.clock())
        previous=None
        if combat is not None and tick-combat.last>300:
            if combat.entered:previous=EndCombatEvent(tick-combat.start)
            self._combat_queue.discard(player.entity_id)
            state._combat=combat=None
        if combat is None:
            if attacker is None:return previous
            if not isinstance(attacker,Player):
                from .entities import LivingEntity
                if not isinstance(attacker,LivingEntity):return previous
            combat=_Combat(tick)
            if not state.dead:
                if self._combat_queue is None:
                    self._combat_queue=DeadlineQueue(self._expire_combat,capacity=16384,
                                                     auto=self._auto_combat,clock=self.clock)
                try:self._combat_queue.set(player.entity_id,combat.deadline(state._joined))
                except MemoryError:
                    # An exhausted notification queue must not undo committed health.
                    return previous
            state._combat=combat
        else:
            combat.last=tick
            if state.dead:self._combat_queue.discard(player.entity_id)
        return previous

    async def _expire_combat(self,entity_id):
        player=self._by_id.get(entity_id)
        state=self.get(player)
        if not self._live(player,state) or not state.in_combat:return
        combat=state._combat
        now=self.clock()
        deadline=combat.deadline(state._joined)
        if now<deadline:
            # Refresh only at the previous deadline, never allocate a timer per hit.
            self._combat_queue.set(entity_id,deadline)
            return
        state._combat=None
        if combat.entered:await self._send(player,EndCombatEvent(state._tick(now)-combat.start))

    async def tick_combat(self):
        """Process one bounded batch of due combat exits with auto_combat=False."""
        return await self._combat_queue.step() if self._combat_queue is not None else 0

    async def _enter_combat(self,player,combat):
        # A cancelled drain after write must not duplicate entry during sync().
        def written():combat.entered=True
        try:
            await asyncio.wait_for(player.connection.send_packets((EnterCombatEvent(),),on_written=written),
                                   self.write_timeout)
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await player.connection.close()

    async def _death_screen(self,player,state):
        await self._send(player,DeathCombatEvent(player.entity_id,nbt.text_component(state.death_message)))
        combat=state._combat
        if combat is not None and self._live(player,state):
            await self._send(player,EndCombatEvent(combat.last-combat.start))
            state._combat=None

    async def sync(self,player):
        """Resend authoritative HUD/attributes/metadata after an interrupted publish."""
        state=self.get(player)
        if not self._live(player,state) or state.respawning:return False
        await self._send(player,self._attributes(player,state))
        if not self._live(player,state):return False
        await self._experience(player)
        if not self._live(player,state):return False
        await self._health(player,state,force_absorption=True)
        if not self._live(player,state):return False
        if state._combat is not None and not state._combat.entered:
            await self._enter_combat(player,state._combat)
        if state.dead:await self._death_screen(player,state)
        return True

    @staticmethod
    def _amount(value):
        if not math.isfinite(value) or not 0<=value<=1000000:raise ValueError('amount must be finite, 0..1000000')
        return value

    def _end_operation(self,state):
        state.busy=False
        if state.idle is not None:
            if not state.idle.done():state.idle.set_result(None)
            state.idle=None

    def _valid_attacker(self,attacker,instance):
        from .damage_sources import valid_damage_source
        return valid_damage_source(attacker,self.server,instance)

    def _rule_damage(self, player, damage_type, attacker, bypass):
        rules = getattr(self.server, '_game_rules', None)
        return bypass or rules is None or rules.allows_player_damage(player.instance, damage_type, attacker)

    async def damage(self,player,amount,*,damage_type='minecraft:generic',attacker=None,
                     direct=None,position=None,bypass_immunity=False,guard=None,on_commit=None,
                     blocking_amount=None,on_block=None,impact_strength=None,impact_steps=(),impact_restore=None):
        self._amount(amount);state=self.get(player)
        initial_amount=amount
        if impact_restore is not None and type(impact_restore) is not bool:raise ValueError('impact_restore must be bool or None')
        if not isinstance(impact_steps,tuple) or len(impact_steps)>3:raise ValueError('at most three extra impact steps required')
        for direction,strength in impact_steps:
            if len(direction)!=2 or not all(math.isfinite(v) for v in direction) or not math.isfinite(strength) or not 0<=strength<=2:
                raise ValueError('invalid extra impact step')
        if blocking_amount is not None:self._amount(blocking_amount)
        if impact_strength is not None and (not math.isfinite(impact_strength) or not 0<=impact_strength<=1):
            raise ValueError('impact strength must be 0..1')
        if (not self.can_act(player) or state.busy or not amount or
            (not bypass_immunity and (state.invulnerable or player.game_mode in (1,3)))):return False
        if attacker is not None and not self._valid_attacker(attacker,player.instance):return False
        if not self._rule_damage(player,damage_type,attacker,bypass_immunity):return False
        if position is not None and (len(position)!=3 or not all(math.isfinite(v) for v in position)):raise ValueError('finite source position required')
        armor=getattr(self,'_armor_service',None);armor_plan=None;impulse=None
        motion_owner=getattr(self.server,'_player_motion',None)
        # Resolve the exact index in the registry actually sent to this client.
        kind=self.server.registries.index_of('minecraft:damage_type',damage_type)
        before=state.revision;instance=player.instance;state.busy=True
        try:
            if self.server.events.has(PlayerDamageEvent):
                event=await self.server.events.emit(PlayerDamageEvent(player,amount,damage_type,attacker))
                if event.cancelled:return False
                amount=self._amount(event.amount)
            if (not self.can_act(player) or self.get(player) is not state or state.revision!=before or
                player.instance is not instance or not amount):return False
            if not self._rule_damage(player,damage_type,attacker,bypass_immunity):return False
            if not bypass_immunity and (state.invulnerable or player.game_mode in (1,3)):return False
            if guard is not None and not guard():return False
            if attacker is not None and not self._valid_attacker(attacker,instance):return False
            if getattr(self,'_armor_service',None) is not armor:return False
            if getattr(self.server,'_player_motion',None) is not motion_owner:return False
            if armor is not None and armor.immune(player,damage_type):return False
            blocker=getattr(self,'_blocking_service',None)
            if blocker is not None:
                raw=blocking_amount if blocking_amount is not None and amount==initial_amount else amount
                plan=blocker.prepare(player,raw,damage_type,attacker,direct,position)
                if plan is not None:
                    now=self.clock();fresh=bypass_immunity or now>=state.immune_until
                    motion=getattr(self.server,'_player_motion',None)
                    if motion is not None and motion.vitals is self:
                        impulse=motion.prepare_damage_impulse(player,damage_type,attacker,direct,position,
                                             fresh=fresh,blocked=True,strength=impact_strength)
                    if not plan.valid():return False
                    if impulse is not None and not impulse.valid():return False
                    if state.revision!=before or not self.can_act(player):return False
                    if getattr(self.server,'_player_motion',None) is not motion_owner:return False
                    if guard is not None and not guard():return False
                    if not bypass_immunity and (state.invulnerable or player.game_mode in (1,3)):return False
                    plan.commit()
                    if fresh:
                        state.immune_until=now+self.hurt_interval;state.last_damage=0.;state.revision+=1
                    if impulse is not None:impulse.commit()
                    try:
                        if on_block is not None:on_block()
                    finally:
                        await plan.publish()
                    return False
            now=self.clock()
            if armor is not None:
                previous=state.last_damage if not bypass_immunity and now<state.immune_until else None
                armor_plan=armor.prepare(player,amount,damage_type,previous)
                if not armor_plan.valid():return False
                if not armor_plan.accepted:
                    # Falling-block helmet wear precedes native hurt immunity.
                    if guard is not None and not guard():return False
                    armor_plan.commit()
                    return False
                amount=armor_plan.amount
            token=armor.enter_hit(armor_plan) if armor_plan is not None else None
            try:
                for _,_,modifier in tuple(getattr(self,'_damage_modifiers',())):
                    amount=self._amount(modifier(player,amount,damage_type))
            finally:
                if armor_plan is not None:armor.leave_hit(token)
            if (not amount and armor_plan is None) or state.revision!=before or not self.can_act(player):return False
            if armor_plan is None:now=self.clock()
            applied=amount
            if armor_plan is None and not bypass_immunity and now<state.immune_until:
                applied=max(0.,amount-state.last_damage)
            if not applied and armor_plan is None:return False
            absorption=state.absorption
            for limit in tuple(getattr(self,'_absorption_limits',())):
                cap=limit(player)
                if not math.isfinite(cap) or not 0<=cap<=1024:raise ValueError('invalid absorption policy cap')
                absorption=min(absorption,cap)
            if state.revision!=before or not self.can_act(player):return False
            if not bypass_immunity and (state.invulnerable or player.game_mode in (1,3)):return False
            if attacker is not None and not self._valid_attacker(attacker,instance):return False
            if guard is not None and not guard():return False
            if getattr(self,'_armor_service',None) is not armor:return False
            if getattr(self.server,'_player_motion',None) is not motion_owner:return False
            motion=getattr(self.server,'_player_motion',None)
            if motion is not None and motion.vitals is self:
                impulse=motion.prepare_damage_impulse(player,damage_type,attacker,direct,position,
                                  fresh=bypass_immunity or now>=state.immune_until,strength=impact_strength,extra_steps=impact_steps,restore_override=impact_restore)
                if impulse is not None and not impulse.valid():return False
                if state.revision!=before or not self.can_act(player):return False
                if guard is not None and not guard():return False
                if getattr(self.server,'_player_motion',None) is not motion_owner:return False
                if getattr(self,'_armor_service',None) is not armor:return False
            if not bypass_immunity and (state.invulnerable or player.game_mode in (1,3)):return False
            if armor_plan is not None and not armor_plan.commit():return False
            if impulse is not None:impulse.commit()
            if bypass_immunity or now>=state.immune_until:state.immune_until=now+self.hurt_interval
            state.last_damage=armor_plan.incoming if armor_plan is not None else amount
            absorbed=min(absorption,applied);state.absorption=absorption-absorbed
            totem_saved=False;totem_inv=None;totem_slot=None
            state.health=max(0.,state.health-(applied-absorbed));state.revision+=1
            if not state.health:
                base_damage_type=damage_type.removeprefix('minecraft:')
                if self._totem_id>=0 and base_damage_type not in ('out_of_world','generic_kill'):
                    inv_owner=self.server.service('inventory')
                    inv=inv_owner.inventories.get(player) if inv_owner is not None else None
                    if inv is not None:
                        for candidate_slot in (36+inv.selected,45):
                            held=inv.slots[candidate_slot]
                            if held is not None and held.item_id==self._totem_id:
                                inv.slots[candidate_slot]=None if held.count<=1 else held.with_count(held.count-1)
                                inv.bump();totem_slot=candidate_slot;totem_inv=inv_owner
                                state.health=1.;state.dead=False;totem_saved=True
                                break
                if not totem_saved:
                    state.dead=True
                    state.death_location=(instance.level_name,tuple(math.floor(v) for v in player.position))
                    player._handler._last_death_location=state.death_location
                    state.death_message=f'{player.username} died'
            previous=self._record_combat(player,state,attacker) if applied>absorbed else None
            if on_commit is not None:
                try:on_commit()
                except Exception:
                    from ..log import get_logger
                    get_logger('vitals').exception('Damage commit callback failed')
            for observer in tuple(getattr(self,'_damage_observers',())):
                try:observer(player,damage_type,attacker,applied-absorbed)
                except Exception:
                    from ..log import get_logger
                    get_logger('vitals').exception('Damage commit observer failed')
            if state.dead:
                # Publish the committed lifecycle before network IO. Cancelling
                # a drain cannot silently skip inventory/death policy callbacks.
                if self.server.events.has(PlayerDeathEvent):
                    event=await self.server.events.emit(PlayerDeathEvent(player,damage_type,attacker,state.death_message))
                    if not isinstance(event.message,str) or len(event.message)>4096:raise ValueError('invalid death message')
                    state.death_message=event.message
                if not self._live(player,state):return True
            if previous is not None:
                await self._send(player,previous)
                if not self._live(player,state):return True
            if state._combat is not None and not state._combat.entered:
                await self._enter_combat(player,state._combat)
                if not self._live(player,state):return True
            cause=attacker.entity_id+1 if attacker is not None else 0
            direct_id=direct.entity_id+1 if direct is not None else cause
            yaw=0.
            if attacker is not None:
                x,_,z=player.position;ax,_,az=attacker.position
                yaw=math.degrees(math.atan2(az-z,ax-x))-player.rotation[0]
            await self._health(player,state)
            if not self._live(player,state):return True
            await self._entity(player,(DamageEvent(player.entity_id,kind,cause,direct_id,position),HurtAnimation(player.entity_id,yaw)))
            if not self._live(player,state):return True
            if totem_saved:
                if totem_inv is not None:await totem_inv.refresh_inventory(player)
                effects=self.server.service('effects')
                if effects is not None and getattr(effects,'_active',False):
                    await effects.remove(player)
                    await effects.apply(player,'minecraft:regeneration',amplifier=1,duration=900,flags=6)
                    await effects.apply(player,'minecraft:absorption',amplifier=1,duration=100,flags=6)
                    await effects.apply(player,'minecraft:fire_resistance',amplifier=0,duration=800,flags=6)
                await self._entity(player,(EntityStatus(player.entity_id,35),))
                await self._entity(player,(NamedSound('minecraft:item.totem.use',6,player.position,1.,1.),))
            if state.dead:
                await self._entity(player,(EntityStatus(player.entity_id,self._data['death_status']),))
                await self._death_screen(player,state)
            return True
        finally:
            try:
                try:
                    if armor_plan is not None:await armor_plan.publish()
                finally:
                    if impulse is not None:await impulse.publish()
            finally:self._end_operation(state)

    async def heal(self,player,amount,*,guard=None):
        self._amount(amount);state=self.get(player)
        if not self.can_act(player) or not amount or state.healing:return False
        before=state.revision;state.healing=True
        try:
            if self.server.events.has(PlayerHealEvent):
                event=await self.server.events.emit(PlayerHealEvent(player,amount))
                if event.cancelled:return False
                amount=self._amount(event.amount)
            if not self.can_act(player) or state.revision!=before:return False
            if guard is not None and not guard():return False
            value=min(state.max_health,state.health+amount)
            if value==state.health:return False
            state.health=value;state.revision+=1;await self._health(player,state);return True
        finally:state.healing=False

    async def set_absorption(self,player,value):
        if not math.isfinite(value) or not 0<=value<=1024:raise ValueError('absorption must be finite, 0..1024')
        state=self.get(player)
        if not self.can_act(player) or state.absorption==value:return False
        state.absorption=float(value);state.revision+=1
        await self._absorption(player,state);await self._notify(player);return True

    async def set_food(self,player,food,saturation=0.):
        if type(food) is not int or not 0<=food<=20 or not math.isfinite(saturation) or not 0<=saturation<=food:raise ValueError('invalid food/saturation')
        state=self.get(player)
        if not self.can_act(player):return False
        if (state.food,state.saturation)==(food,saturation):return False
        state.food,state.saturation=food,saturation;state.revision+=1
        await self._health(player,state);return True

    async def set_experience(self,player,progress,level=0,total=0):
        if not math.isfinite(progress) or not 0<=progress<=1 or any(type(n) is not int or not 0<=n<=0x7fffffff for n in (level,total)):
            raise ValueError('invalid experience')
        state=self.get(player)
        if not self.can_act(player):return False
        if (state.progress,state.level,state.experience)==(progress,level,total):return False
        state.progress,state.level,state.experience=progress,level,total;state.revision+=1
        await self._experience(player);return True

    async def _experience(self,player):
        """Serialize every XP HUD writer and recapture canonical XP after waits."""
        locks=getattr(self,'_xp_locks',None)
        if locks is None:locks=self._xp_locks=WeakValueDictionary()
        lock=locks.get(player)
        if lock is None:lock=locks[player]=asyncio.Lock()
        service=getattr(self,'_experience_service',None)
        if service is not None and service._active and service._actor_room(player):service._pending_xp.add(player)
        async with lock:
            token=_XP_WRITER.set((self,player))
            try:
                for _ in range(3):
                    state=self.get(player)
                    if not self._live(player,state):
                        if service is not None:service._pending_xp.discard(player)
                        return
                    values=(state.progress,state.level,state.experience)
                    if not await self._send(player,SetExperience(*values)):
                        if service is not None:service._pending_xp.discard(player)
                        return
                    if self.get(player) is state and values==(state.progress,state.level,state.experience):
                        if service is not None:service._pending_xp.discard(player)
                        return
            finally:
                _XP_WRITER.reset(token)
                if service is not None and player in service._pending_xp:service._schedule()

    async def set_max_health(self,player,value,*,fill=False):
        if not math.isfinite(value) or not 0<value<=1024:raise ValueError('max_health must be in (0,1024]')
        state=self.get(player)
        if not self.can_act(player):return False
        health=value if fill else min(state.health,value)
        if (state.max_health,state.health)==(value,health):return False
        state.max_health,state.health=value,health;state.revision+=1
        await self._entity(player,(self._attributes(player,state),));await self._health(player,state);return True

    def _home(self,player):
        home=player.spawn_instance
        if home is not None and self.server.instances.get(home.name) is home:
            return home,player.spawn
        return player.instance,player.spawn if home is None else player.instance.spawn

    async def _spawn_position(self,player):
        home,spawn=self._home(player)
        await self._send(player,SetSpawnPosition(home.level_name,tuple(math.floor(v) for v in spawn)))

    async def respawn(self,player,position=None,rotation=(0.,0.),*,instance=None):
        """Accept one respawn request. A temporary job waits for old chunk ACKs.

        Returns acceptance, not client loading completion. PlayerRespawnedEvent
        announces the transport reset; normal chunk streaming still waits ACKs.
        """
        state=self.get(player)
        if not self._live(player,state) or not state.dead or state.respawning or player in self._jobs:return False
        home,spawn=self._home(player)
        target=instance if instance is not None else home if position is None else player.instance
        if self.server.instances.get(target.name) is not target:raise ValueError('unknown respawn instance')
        p=(spawn if instance is None else target.spawn) if position is None else position
        e=target.encoder
        if (len(p)!=3 or not all(math.isfinite(v) and abs(v)<30000000 for v in p) or not e.min_y<=p[1]<e.min_y+e.height or
            len(rotation)!=2 or not all(math.isfinite(v) for v in rotation)):
            raise ValueError('invalid respawn position/rotation')
        state.respawning=True
        if state.busy and state.idle is None:state.idle=asyncio.get_running_loop().create_future()
        job=asyncio.create_task(self._respawn(player,state,p,rotation,self._epoch,target,position is None and instance is None),name='respawn-'+str(player.entity_id))
        self._jobs[player]=job;return True

    async def _respawn(self,player,state,position,rotation,epoch,target,uses_default):
        reset=False
        try:
            if state.idle is not None:await asyncio.shield(state.idle)
            transfer=player._handler._transfer_task
            if transfer is not None:
                await asyncio.shield(transfer)
            if not self._live(player,state) or epoch!=self._epoch:return
            before=state.revision;instance=player.instance
            event=PlayerRespawnEvent(player,position,rotation,uses_default_spawn=uses_default,instance=target)
            if self.server.events.has(PlayerRespawnEvent):await self.server.events.emit(event)
            if (event.cancelled or not self._live(player,state) or self.get(player) is not state or
                state.revision!=before or player.instance is not instance or epoch!=self._epoch):return
            target=event.instance
            if target is None or self.server.instances.get(target.name) is not target:
                return
            p,r=event.position,event.rotation;e=target.encoder
            if (len(p)!=3 or not all(math.isfinite(v) and abs(v)<30000000 for v in p) or
                not e.min_y<=p[1]<e.min_y+e.height or len(r)!=2 or not all(math.isfinite(v) for v in r)):
                raise ValueError('invalid respawn position/rotation')
            reset=True
            if not await player._handler.reload_world(tuple(p),tuple(r),state.death_location,
                    event_timeout=self.write_timeout,resolve=event.resolve,destination=target,
                    guard=lambda:self._live(player,state) and self.get(player) is state
                    and state.revision==before and player.instance is instance and epoch==self._epoch):
                return
            if not self._live(player,state):return
            state.respawning=False
            await self._notify(player)
            if self.server.events.has(PlayerRespawnedEvent):await self.server.events.emit(PlayerRespawnedEvent(player,self.write_timeout))
        except asyncio.CancelledError:
            if reset and not player.connection.closing:await player.connection.close()
            raise
        except (ConnectionError,OSError,asyncio.TimeoutError):
            if reset and not player.connection.closing:await player.connection.close()
        except Exception:
            player.connection.log.exception('Respawn failed')
            if reset:await player.connection.close()
        finally:
            state.respawning=False
            if self._jobs.get(player) is asyncio.current_task():self._jobs.pop(player,None)

    async def on_world_reset(self,event):
        player=event.player;state=self.get(player)
        if not self._live(player,state):return
        if state.respawning and not event.preserve_data:
            state._combat=None;state._joined=self.clock()
            had_absorption=state.absorption>0 or state.sent_absorption>0
            state.health=state.max_health;state.food=20;state.saturation=5.;state.dead=False
            state.absorption=state.sent_absorption=0.
            state.immune_until=_NEVER;state.last_damage=0.;state.revision+=1
            if had_absorption:
                await self._send(player,EntityMetadata(player.entity_id,((self._data['absorption_key'],3,0.),)))
        await self._send(player,ServerDifficulty(self.difficulty))
        await self._send(player,self._attributes(player,state))
        await self._spawn_position(player)
        await self._experience(player)
        await self._send(player,UpdateHealth(state.health,state.food,state.saturation))

    async def on_packet(self,event):
        if event.cancelled or event.connection.state is not State.PLAY or not event.connection.play_joined:return
        player=event.connection.play.player;state=self.get(player)
        if not self._live(player,state):return
        if isinstance(event.packet,ClientCommand) and event.packet.action==0:
            event.cancelled=True;await self.respawn(player)
        elif (state.dead or state.respawning) and isinstance(event.packet,_ACTIONS):
            event.cancelled=True
            if isinstance(event.packet,(PlayerDigging,UseItemOn,UseItem)) and event.packet.sequence>=0:
                await self._send(player,BlockAck(event.packet.sequence))

    def on_pickup(self,event):
        if not self.can_act(event.player):event.cancelled=True

    async def on_leave(self,event):
        player=event.player;job=self._jobs.pop(player,None)
        if job is not None and job is not asyncio.current_task():
            job.cancel();await asyncio.gather(job,return_exceptions=True)
        if self._combat_queue is not None:self._combat_queue.discard(player.entity_id)
        self._states.pop(player,None);self._by_id.pop(player.entity_id,None)

    async def close(self):
        self._active=False;self._epoch+=1
        if self._combat_queue is not None:
            await self._combat_queue.close()
            self._combat_queue=None
        jobs=tuple(j for j in self._jobs.values() if j is not asyncio.current_task())
        for job in jobs:job.cancel()
        if jobs:await asyncio.gather(*jobs,return_exceptions=True)
        self._jobs.clear()
        for player,state in tuple(self._states.items()):
            if player.connection.closing:continue
            if state.dead or state.respawning:
                await player.connection.disconnect('Sağlık modülü kaldırıldı')
            else:
                if state.in_combat and state._combat.entered:
                    await self._send(player,EndCombatEvent(state._tick(self.clock())-state._combat.start))
                    state._combat=None
                await self._send(player,UpdateHealth(20.,20,5.))
                await self._send(player,SetExperience())
                await self._send(player,EntityAttributes(player.entity_id,((self._data['attributes']['generic.max_health'],20.,()),)))
                await self._notify(player)
