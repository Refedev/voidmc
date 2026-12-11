"""Optional melee policy for players and application-owned living entities."""
import asyncio
import math
import random
from pathlib import Path
import struct

from ..events import (PacketReceiveEvent,PlayerLeaveEvent,PlayerAttackEvent,PlayerEntityEvent,PlayerRespawnedEvent,
                      PlayerFlightEvent,PlayerGameModeChangedEvent,PlayerDeathEvent,PlayerWorldResetEvent,PlayerSprintEvent,PlayerEquipmentEvent,PlayerJoinEvent,PlayerSweepEvent)
from ..protocol.state import State
from ..protocol.packets.vitals import Attack
from ..protocol.packets.entities import EntityVelocity,EntityAnimation
from ..protocol.packets.effects import NamedSound,SimpleParticle
from ..protocol.packets.gameplay import PlayerInput,PlayerAction
from ..world.melee import melee_data,attack_charge,attack_damage,extra_direction,critical_ready
from ..world.experience import f32
from .player_impulse import PlayerImpulse
from ..world.sweep import sweep_data,sweep_ready,sweep_base
from ..world.fire import fire_data
from ..world.melee import damage_scale
from .attack_context import AttackWeapon, AttackBreach
from ..game_data import game_data
from .entities import LivingEntity
from .block_rules import BlockInteractionRules,_Context,PlanRejected
from .item_damage import ItemDamagePlan
from ..world.durability import durability_data

_DEFAULT_EQUIPMENT=(None,)*6
_STATS=None
_NEVER=-math.inf
_UNENCHANTED=(0.,0.,0.,0,0)


def combat_data():
    global _STATS
    if _STATS is None:_STATS=(Path(__file__).parents[1]/'data/combat_stats.bin').read_bytes()
    return _STATS


class _Fighter:
    __slots__=('last_attack','busy','flags','weapon_id','revision')
    def __init__(self):self.last_attack=_NEVER;self.busy=False;self.flags=0;self.weapon_id=-1;self.revision=0
    @property
    def crouching(self):return bool(self.flags&1)
    @crouching.setter
    def crouching(self,value):self.flags=self.flags|1 if value else self.flags&~1
    @property
    def flying(self):return bool(self.flags&2)
    @flying.setter
    def flying(self,value):self.flags=self.flags|2 if value else self.flags&~2
    @property
    def sprinting(self):return bool(self.flags&4)
    @sprinting.setter
    def sprinting(self,value):self.flags=self.flags|4 if value else self.flags&~4


def equipment_armor(equipment):
    armor=toughness=0.;stats=combat_data()
    for slot in range(2,6):
        item=equipment[slot]
        if item is None:continue
        if type(item.item_id) is not int or not 0<=item.item_id<len(stats)//22:raise ValueError('invalid combat item ID')
        record=struct.unpack_from('>5fBB',stats,item.item_id*22)
        if record[5]&(1<<slot):armor+=record[2];toughness+=record[3]
    return armor,toughness


class PlayerCombatModule:
    """Common melee defaults and armor; applications may alter PlayerAttackEvent.

    Equipment is a callable returning six canonical stacks (main/off hand,
    boots/legs/chest/head). Missing equipment means bare hands and no armor.
    Special piercing/kinetic/extended-range weapons are deliberately rejected.
    """
    def __init__(self,vitals,*,inventory=None,equipment=None,entities=None,effects=None,exhaustion=None,reach=3.,base_damage=1.,base_speed=4.,knockback=.4,rng=None,max_players=1024,movement_speed=None,allied=None):
        if type(max_players) is not int or not 1<=max_players<=4096:raise ValueError('max_players must be 1..4096')
        if not all(math.isfinite(v) for v in (reach,base_damage,base_speed,knockback)):raise ValueError('finite combat values required')
        if not 0<reach<=6 or not 0<=base_damage<=1024 or not 0<base_speed<=100 or not 0<=knockback<=1:
            raise ValueError('combat settings outside bounds')
        self.inventory=getattr(inventory,'inventory_owner',inventory)
        self.vitals=vitals;self.equipment=equipment if equipment is not None else (
            self.inventory.equipment if self.inventory is not None else None)
        self.entities=entities
        self.rng = rng
        if self.inventory is not None and rng is None:
            self.rng = random.Random()
        self.effects,self.exhaustion=effects,exhaustion
        for value in (movement_speed,allied):
            if value is not None and not callable(value):raise TypeError('movement_speed/allied must be pure synchronous callables')
        self._movement_speed,self.allied=movement_speed,allied
        self.reach,self.base_damage,self.base_speed,self.knockback=reach,base_damage,base_speed,knockback
        self._active=False;self._fighters={};self._stats=None;self._rules=None;self.server=None;self.max_players=max_players

    def setup(self,context):
        provider=self.vitals._context
        if self._active or not self.vitals._active or provider is None or provider.server is not context.server:
            raise ValueError('install the vitality provider on this server first')
        if getattr(self.vitals,'_combat',None) is not None:raise ValueError('vitality provider already has a combat policy')
        if self.entities is not None and (not self.entities._active or self.entities.server is not context.server):
            raise ValueError('install the entity provider on this server first')
        if self.effects is not None and (not self.effects._active or self.effects.vitals is not self.vitals):
            raise ValueError('install the matching effects provider first')
        if self.inventory is not None:
            parent = self.inventory._context
            if parent is None or parent._closed or parent.server is not context.server:
                raise ValueError('install matching canonical inventory before combat')
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
            self._wear_costs = durability_data()
            self._unbreaking = context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        self._stats=combat_data();self._rules=BlockInteractionRules();self._melee=melee_data();self._sweep=sweep_data();self._clock_origin=self.vitals.clock()
        self._enchantments={name:context.server.registries.index_of('minecraft:enchantment','minecraft:'+name)
                            for name in ('sharpness','smite','knockback')}
        self._sweeping_id=context.server.registries.index_of('minecraft:enchantment','minecraft:sweeping_edge')
        self._fire_id=context.server.registries.index_of('minecraft:enchantment','minecraft:fire_aspect')
        self._mace_id=game_data().item_id('mace')
        self._density_id=context.server.registries.index_of('minecraft:enchantment','minecraft:density')
        self._breach_id=context.server.registries.index_of('minecraft:enchantment','minecraft:breach')
        self._wind_burst_id=context.server.registries.index_of('minecraft:enchantment','minecraft:wind_burst')
        self._active=True;self.server=context.server;self.vitals._combat=self
        context.add_cleanup(self._clear)
        context.add_cleanup(provider.add_async_cleanup(context.aclose))
        if self.entities is not None:context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        if self.effects is not None:context.add_cleanup(self.effects._context.add_async_cleanup(context.aclose))
        context.on(PacketReceiveEvent,self.on_packet,priority=-50)
        context.on(PlayerLeaveEvent,lambda e:self._fighters.pop(e.player,None))
        context.on(PlayerRespawnedEvent,lambda e:self._fighters.pop(e.player,None))
        context.on(PlayerDeathEvent,lambda e:self._fighters.pop(e.player,None))
        context.on(PlayerWorldResetEvent,lambda e:self._fighters.pop(e.player,None))
        context.on(PlayerFlightEvent,self.on_flight)
        context.on(PlayerGameModeChangedEvent,self.on_game_mode)
        context.on(PlayerSprintEvent,self.on_sprint,priority=-50)
        context.on(PlayerEquipmentEvent,self.on_equipment,priority=-50)
        context.on(PlayerJoinEvent,self.on_join,priority=20)

    def _clear(self):
        self._active=False;self._fighters.clear();self.server=None
        if getattr(self.vitals,'_combat',None) is self:self.vitals._combat=None

    def _record(self,item_id):
        if type(item_id) is not int or not 0<=item_id<len(self._stats)//22:raise ValueError('invalid combat item ID')
        return struct.unpack_from('>5fBB',self._stats,item_id*22)

    def weapon(self,item_id):
        damage,speed,armor,toughness,minimum,mask,special=self._record(item_id)
        return max(0.,self.base_damage+damage),max(.01,self.base_speed+speed),minimum,bool(special)

    def armor(self,equipment):
        return equipment_armor(equipment)

    def _equipment(self,player):
        equipment=tuple(self.equipment(player)) if self.equipment is not None else _DEFAULT_EQUIPMENT
        if len(equipment)!=6:raise ValueError('equipment must contain six canonical slots')
        return equipment

    def _fighter(self,player):
        fighter=self._fighters.get(player)
        if fighter is None and len(self._fighters)<self.max_players:fighter=self._fighters[player]=_Fighter()
        return fighter

    def _sync_weapon(self,player,fighter,item):
        identity=item.item_id if item is not None else 0
        if fighter.weapon_id==-1:fighter.weapon_id=identity
        elif fighter.weapon_id!=identity:
            fighter.weapon_id=identity;fighter.last_attack=self.vitals.clock();fighter.revision=(fighter.revision+1)&2147483647

    def on_equipment(self,event):
        player=event.player
        if not self._active or player.connection.server is not self.server or player.connection.closing:return
        fighter=self._fighter(player)
        if fighter is not None:self._sync_weapon(player,fighter,event.equipment[0])

    async def on_join(self,event):
        fighter=self._fighter(event.player)
        if fighter is None:await event.player.disconnect('Combat player capacity reached')
        else:self._sync_weapon(event.player,fighter,self._equipment(event.player)[0])

    def _profile(self,item):
        entries=item.enchantments if item is not None else ()
        if not entries:return _UNENCHANTED
        sharp=smite=extra=0.;sweeping=fire=0
        for identity,level in entries:
            if identity==self._fire_id:
                if level>fire_data()['fire_aspect_max']:return None
                fire=level;continue
            if identity==self._sweeping_id:
                if level>self._sweep['sweeping_edge']:return None
                sweeping=level;continue
            for name,key in self._enchantments.items():
                if identity!=key:continue
                row=self._melee['enchantments'][name]
                if level>row['maximum']:return None
                value=f32(row['base']+f32((level-1)*row['per_level']))
                if name=='knockback':extra=f32(value/2)
                elif name=='sharpness':sharp=value
                else:smite=value
        return sharp,smite,extra,sweeping,fire

    def _apply_enchant(self,base,target,profile):
        damage=f32(base+profile[0])
        if profile[1] and self.entities is not None and self.entities.contains(target) and target.kind.name in self._melee['smite_types']:
            damage=f32(damage+profile[1])
        return damage

    def _enchanted(self,item,base,target):
        profile=self._profile(item)
        return None if profile is None else (self._apply_enchant(base,target,profile),profile[2])

    def _climbing(self,player):
        pos=tuple(math.floor(v) for v in player.position);e=player.instance.encoder
        if not e.min_y<=pos[1]<e.min_y+e.height:return False
        state=player.instance.get_block(*pos);block=self._rules.data.block(state)
        if block.name in self._melee['climbable']:return True
        if block.name.endswith('_trapdoor'):
            props=block.properties(state)
            if props.get('open') is True and pos[1]>e.min_y:
                value=player.instance.get_block(pos[0],pos[1]-1,pos[2]);below=self._rules.data.block(value)
                return below.name=='ladder' and below.properties(value).get('facing')==props.get('facing')
        return False

    def _attack_state(self,player,fighter):
        motion=getattr(self.server,'_player_motion',None)
        state=motion._ensure(player) if motion is not None and motion.vitals is self.vitals else None
        fall=state.fall if state is not None else 0.
        eligible=fall>0 and not player.on_ground and not fighter.flying and not fighter.sprinting
        water=motion._water(player,player.position,motion._solvers[state.pose].height) if eligible else False
        climb=self._climbing(player) if eligible else False
        blind=self.effects.level(player,'blindness') if self.effects is not None else 0
        return (player.instance,player.position,player.rotation,player.on_ground,player.movement_epoch,
                fighter.flags,state,state.revision if state is not None else None,fall,water,climb,blind,player.game_mode,
                state.known if state is not None else (0.,0.,0.),fighter.revision)

    def _move_speed(self,player):
        value=self._sweep['movement_speed'] if self._movement_speed is None else self._movement_speed(player)
        if not math.isfinite(value) or not 0<=value<=1024:raise ValueError('movement speed must be finite in 0..1024')
        return f32(value)

    def _body(self,actor):
        entity=isinstance(actor,LivingEntity)
        if entity:width,height=f32(actor.width),f32(actor.height)
        else:
            motion=getattr(self.server,'_player_motion',None);state=motion._states.get(actor) if motion is not None else None
            solver=motion._solvers[state.pose] if state is not None else None
            width,height=(solver.width,solver.height) if solver is not None else (f32(.6),f32(1.8))
        x,y,z=actor.position;r=width/2
        return x-r,y,z-r,x+r,y+height,z+r

    def _sweep_alive(self,actor,instance):
        if actor.instance is not instance:return False
        if self.entities is not None and self.entities.contains(actor):return not actor.dead
        return self.vitals.can_act(actor) and actor.game_mode!=3

    def _collect_sweep(self,attacker,primary):
        body=self._body(primary);area=tuple(v-d if i<3 else v+d for i,(v,d) in enumerate(zip(body,(1.,.25,1.,1.,.25,1.))))
        result=[];instance=attacker.instance
        def consider(actor):
            if actor is attacker or actor is primary or not self._sweep_alive(actor,instance):return
            if sum((a-b)**2 for a,b in zip(actor.position,attacker.position))>=9.:return
            box=self._body(actor)
            if all(box[i]<area[i+3] and box[i+3]>area[i] for i in range(3)):result.append(actor)
        for player in instance.players:consider(player)
        if self.entities is not None:
            x,_,z=attacker.position
            for cx in range(math.floor(x-3)//16,math.floor(x+3)//16+1):
                for cz in range(math.floor(z-3)//16,math.floor(z+3)//16+1):
                    for identity in self.entities._cells.get((instance,cx,cz),()):
                        actor=self.entities.get(identity)
                        if actor is not None:consider(actor)
        budget=max(self.max_players,self.server.cfg.max_players)+(self.entities.max_entities if self.entities is not None else 0)
        if len(result)>budget:raise MemoryError('canonical sweep actor budget exceeded')
        result.sort(key=lambda actor:actor.entity_id);return tuple(result)

    async def _sweep_fx(self,player,after,guard):
        if not guard():return
        instance=after[0][0];position=after[0][1];height=after[1]
        direction=extra_direction(after[0][2][0])
        point=(position[0]-direction[0],position[1]+height*.5,position[2]-direction[1])
        packet=SimpleParticle(self._sweep['particle'],point,(-direction[0],0.,-direction[1]))
        players=tuple(p for p in instance.players if p.connection.play_joined and not p.connection.closing
                      and sum((math.floor(v)+.5-t)**2 for v,t in zip(p.position,point))<32**2)
        async def send(p):
            if guard() and p.instance is instance:await self.vitals._send(p,packet)
        for start in range(0,len(players),16):await asyncio.gather(*(send(p) for p in players[start:start+16]))

    async def _perform_sweep(self,attacker,primary,targets,item,profile,scaled,charge,after,guard):
        if not guard():return False,None
        if self.server.events.has(PlayerSweepEvent):
            event=await self.server.events.emit(PlayerSweepEvent(attacker,primary,targets,weapon=item,charge=charge))
            if event.cancelled:return False,None
            if (event.player,event.primary,event.targets,event.weapon,event.charge)!=(attacker,primary,targets,item,charge):raise ValueError('sweep hook can cancel; retain prepared source and targets')
        if not guard():return False,None
        direction=extra_direction(after[0][2][0]);error=None
        try:await self._sound(attacker,'sweep',instance=after[0][0],position=after[0][1])
        except BaseException as exc:error=exc
        with AttackWeapon(attacker,item):
            for index,target in enumerate(targets):
                if not guard():break
                entity=self.entities is not None and self.entities.contains(target)
                physics=self.entities._motion if entity else None;armor=None if entity else getattr(self.vitals,'_armor_service',None)
                defense=_DEFAULT_EQUIPMENT if entity else self._equipment(target)
                accepted=False;fresh=False
                fire=getattr(self.vitals,'_fire_service',None) if profile[4] else None;burn=None
                def valid():
                    nonlocal fresh
                    valid=(guard() and self._sweep_alive(target,after[0][0]) and sum((a-b)**2 for a,b in zip(target.position,after[0][1]))<9.
                           and (self.allied is None or not self.allied(attacker,target))
                           and (not entity or self.entities._motion is physics)
                           and (entity or getattr(self.vitals,'_armor_service',None) is armor)
                           and (not profile[4] or getattr(self.vitals,'_fire_service',None) is fire)
                           and (burn is None or burn.valid())
                           and (entity or armor is not None or self._equipment(target)==defense))
                    if valid and entity:fresh=self.entities.clock()>=target._immune_until
                    return valid
                if not valid():continue
                if fire is not None:burn=fire.prepare(target,self._fire_seconds(profile[4]))
                raw=f32(self._apply_enchant(sweep_base(scaled,profile[3]),target,profile)*charge)
                amount=raw if entity or armor is not None else self.reduce_armor(raw,*self.armor(defense))
                def committed():
                    nonlocal accepted
                    accepted=True
                    if burn is not None:burn.commit()
                    if physics is not None and not target.dead:
                        if not physics.tracked(target) and 0 < target.width <= 4 and 0 < target.height <= 8:
                            try:physics.track(target)
                            except (ValueError,MemoryError):pass
                        if fresh:physics.knockback(target,(target.position[0]-after[0][1][0],target.position[2]-after[0][1][2]),strength=f32(.4))
                        physics.knockback(target,(-direction[0],-direction[1]),strength=f32(.4))
                kwargs={} if entity else dict(blocking_amount=raw,impact_steps=((direction,f32(.4)),),impact_restore=False)
                try:
                    try:await (self.entities if entity else self.vitals).damage(target,amount,attacker=attacker,damage_type='minecraft:player_attack',guard=valid,on_commit=committed,**kwargs)
                    finally:
                        if burn is not None:await burn.publish()
                except BaseException as exc:
                    if error is None:error=exc
                    if not accepted:break
                finally:
                    if burn is not None:burn.abort()
                if index%8==7:await asyncio.sleep(0)
        if guard():
            try:await self._sweep_fx(attacker,after,guard)
            except BaseException as exc:
                if error is None:error=exc
        return True,error

    @staticmethod
    def _fire_seconds(level):
        row=fire_data()['fire_aspect'];return f32(row['base']+f32((level-1)*row['per_level_above_first']))

    async def _sound(self,player,name,*,instance=None,position=None):
        instance=player.instance if instance is None else instance;position=player.position if position is None else position
        packet=NamedSound('minecraft:entity.player.attack.'+name,7,position,1.,1.)
        players=tuple(p for p in instance.players if p.connection.play_joined and not p.connection.closing
                      and sum((a-b)**2 for a,b in zip(p.position,position))<16**2)
        for start in range(0,len(players),16):await asyncio.gather(*(self.vitals._send(p,packet) for p in players[start:start+16]))

    @staticmethod
    def reduce_armor(damage,armor,toughness,*,breach=0):
        reduction=min(20.,max(armor/5,armor-damage/(2+toughness/4)))
        frac=(reduction/25)*max(0.,1.-.15*breach) if breach>0 else (reduction/25)
        return damage*(1-frac)

    def _reachable(self,attacker,target):
        entity=self.entities is not None and self.entities.contains(target)
        if (attacker is target or not self._active or not self.vitals.can_act(attacker) or
            not attacker.can_interact or attacker.instance is not target.instance or attacker.game_mode==3):return False
        if entity:
            if target.dead or not self.entities.visible_to(attacker,target):return False
        elif not self.vitals.can_act(target) or not target.can_interact:return False
        x,y,z=attacker.position;tx,ty,tz=target.position
        if not attacker.has_chunk(math.floor(tx)//16,math.floor(tz)//16):return False
        if not entity and not target.has_chunk(math.floor(x)//16,math.floor(z)//16):return False
        source,actor=self._fighters.get(attacker),self._fighters.get(target)
        crouch=source is not None and source.crouching and not source.flying
        short=actor is not None and actor.crouching and not actor.flying
        origin=(x,y+(1.27 if crouch else 1.62),z);r=(target.width if entity else self.vitals._data['player_width'])/2
        h=target.height if entity else (1.5 if short else self.vitals._data['player_height'])
        point=(max(tx-r,min(tx+r,x)),max(ty,min(ty+h,origin[1])),max(tz-r,min(tz+r,z)))
        delta=tuple(b-a for a,b in zip(origin,point));distance=math.sqrt(sum(v*v for v in delta))
        if distance>self.reach:return False
        if distance<1e-8:return True
        direction=tuple(v/distance for v in delta)
        try:hit=self._rules._ray(_Context(attacker.instance),origin,direction,distance,False,attacker.has_chunk)
        except PlanRejected:return False
        return hit is None or hit[0]>=distance-1e-7

    async def attack(self,attacker,target):
        if not self._reachable(attacker,target):return False
        fighter=self._fighter(attacker)
        if fighter is None or fighter.busy:return False
        entity=self.entities is not None and self.entities.contains(target)
        source=self._equipment(attacker);defense=_DEFAULT_EQUIPMENT if entity else self._equipment(target)
        item=source[0];self._sync_weapon(attacker,fighter,item)
        base,speed,minimum,special=self.weapon(item.item_id if item else 0)
        if self.effects is not None and self.effects._active:
            haste=self.effects.level(attacker,'haste')
            fatigue=self.effects.level(attacker,'mining_fatigue')
            speed=max(.01,speed*(1.+.1*haste)*max(.1,1.-.1*fatigue))
        bonus=self.effects.attack_bonus(attacker) if self.effects is not None else 0.
        base=f32(max(0.,base+bonus))
        if special:return False
        now=self.vitals.clock();charge=attack_charge(now,fighter.last_attack,speed,self._clock_origin)
        if charge<minimum:return False
        signature=self._attack_state(attacker,fighter)
        strong=charge>self._melee['strong_threshold'];sprint=strong and fighter.sprinting
        critical=strong and not fighter.flying and critical_ready(signature[8],signature[3],signature[10],signature[9],signature[11],False,fighter.sprinting)
        profile=self._profile(item)
        if profile is None:return False
        breach_lvl=wind_burst_lvl=density_lvl=0
        if item is not None:
            for eid,elvl in item.enchantments:
                if eid==self._breach_id:breach_lvl=max(breach_lvl,elvl)
                elif eid==self._density_id:density_lvl=max(density_lvl,elvl)
                elif eid==self._wind_burst_id:wind_burst_lvl=max(wind_burst_lvl,elvl)
        sg=getattr(self.server,'_special_gear',None)
        gliding=sg is not None and sg._active and sg.is_fall_flying(attacker)
        mace_fall=signature[8]
        is_mace_smash=(item is not None and item.item_id==self._mace_id and mace_fall>1.5 and not gliding and not signature[3])
        if is_mace_smash:critical=False
        enchanted,extra=self._apply_enchant(base,target,profile),profile[2]
        if sprint:extra=f32(extra+self._melee['sprint_knockback'])
        raw_amount,magic_bonus=attack_damage(base,enchanted,charge,critical)
        if is_mace_smash:
            smash_bonus=(4.*min(3.,mace_fall)+2.*min(5.,max(0.,mace_fall-3.))+max(0.,mace_fall-8.)+.5*density_lvl*mace_fall)
            raw_amount=f32(raw_amount+smash_bonus)
        move_speed=self._move_speed(attacker)
        sweep=signature[6] is not None and sweep_ready(strong,critical,sprint,attacker.on_ground,signature[13],move_speed,item is not None and item.item_id in self._sweep['swords'])
        direction=extra_direction(attacker.rotation[0]);extra_steps=((direction,extra),) if extra else ()
        armor_owner=None if entity else getattr(self.vitals,'_armor_service',None)
        motion_owner=None if entity else getattr(self.server,'_player_motion',None)
        native_impulse=motion_owner is not None and motion_owner.vitals is self.vitals
        source_motion=getattr(self.server,'_player_motion',None);source_plan=None
        target_physics=self.entities._motion if entity else None
        if extra and source_motion is not None and signature[6] is not None:
            state=signature[6];vx,vy,vz=state.velocity
            if vx or vz:source_plan=PlayerImpulse(source_motion,attacker,state,(vx*.6,vy,vz*.6),owner=False,trackers=False)
        if entity:
            m_arm,m_tgh=0.,0.
            abilities=getattr(self.server,'_mob_abilities',None)
            if abilities is not None and abilities._active:
                a0,t0=abilities.armor_of(target);m_arm+=a0;m_tgh+=t0
            taming=getattr(self.server,'_taming',None)
            if taming is not None and taming._active:
                m_arm+=taming.mount_armor_points(target)
            amount=self.reduce_armor(raw_amount,m_arm,m_tgh,breach=breach_lvl) if m_arm>0 else raw_amount
        else:
            amount=raw_amount if armor_owner is not None else self.reduce_armor(raw_amount,*self.armor(defense),breach=breach_lvl)
        fighter.busy=True;wear=None;did_commit=False;finished=False;result=False;fresh=False;stopped=False
        sweep_plan=None;did_sweep=False;sweep_error=None;burn=None
        fire=getattr(self.vitals,'_fire_service',None) if profile[4] else None
        def publication_valid():
            return (self._active and self._fighters.get(attacker) is fighter and attacker.instance is signature[0]
                    and attacker.movement_epoch==signature[4] and not attacker.connection.closing)
        try:
            if self.server.events.has(PlayerAttackEvent):
                event=await self.server.events.emit(PlayerAttackEvent(attacker,target,amount))
                if event.cancelled:return False
                if event.damage!=amount:raw_amount=event.damage
                amount=event.damage
            self.vitals._amount(amount)
            if (not amount or not self._reachable(attacker,target) or self._fighters.get(attacker) is not fighter or
                self._attack_state(attacker,fighter)!=signature or source!=self._equipment(attacker) or
                (self.effects is not None and bonus!=self.effects.attack_bonus(attacker)) or
                (not entity and defense!=self._equipment(target))):
                return False
            if fire is not None:burn=fire.prepare(target,self._fire_seconds(profile[4]))
            fighter.last_attack=now
            if self.inventory is not None and item is not None:
                inv = self.inventory.inventories.get(attacker)
                if inv is None or inv.held!=item:return False
                cost = self._wear_costs[item.item_id]
                if cost:
                    wear = ItemDamagePlan(self.inventory,attacker,cost,self._unbreaking,self.rng)
            def guard():
                nonlocal fresh
                valid=(self._reachable(attacker,target) and self._fighters.get(attacker) is fighter
                       and source==self._equipment(attacker) and self._attack_state(attacker,fighter)==signature
                       and (wear is None or wear.valid()) and (source_plan is None or source_plan.valid())
                       and (not entity or self.entities._motion is target_physics)
                       and (entity or getattr(self.vitals,'_armor_service',None) is armor_owner)
                       and (entity or getattr(self.server,'_player_motion',None) is motion_owner)
                       and (self.effects is None or bonus==self.effects.attack_bonus(attacker))
                       and (not profile[4] or getattr(self.vitals,'_fire_service',None) is fire)
                       and (burn is None or burn.valid())
                       and (not sweep or self._move_speed(attacker)==move_speed)
                       and (entity or defense==self._equipment(target)))
                if valid and entity:fresh=self.entities.clock()>=target._immune_until
                return valid
            provider=self.entities if entity else self.vitals
            def committed():
                nonlocal did_commit,stopped,sweep_plan
                did_commit=True
                if wear is not None:wear.commit()
                if burn is not None:burn.commit()
                if wear is not None and wear.committed:self._sync_weapon(attacker,fighter,self._equipment(attacker)[0])
                if self.exhaustion is not None:self.exhaustion(attacker,.1,reason='attack')
                motion=target_physics
                if extra:
                    if source_plan is not None:source_plan.commit()
                    if self._fighters.get(attacker) is fighter:stopped=fighter.sprinting;fighter.sprinting=False
                    if source_motion is not None and source_motion._states.get(attacker) is signature[6] and signature[6] is not None:
                        if signature[6].sprinting:
                            signature[6].sprinting=False;signature[6].revision+=1;stopped=True
                if motion is not None and not target.dead:
                    if not motion.tracked(target) and 0 < target.width <= 4 and 0 < target.height <= 8:
                        try:motion.track(target)
                        except (ValueError,MemoryError):pass
                    dx,dz=target.position[0]-attacker.position[0],target.position[2]-attacker.position[2]
                    if math.hypot(dx,dz)<1e-8:
                        yaw=math.radians(attacker.rotation[0]);dx,dz=-math.sin(yaw),math.cos(yaw)
                    if fresh and self.knockback:motion.knockback(target,(dx,dz),strength=f32(self.knockback))
                    if extra:motion.knockback(target,(-direction[0],-direction[1]),strength=extra)
                if sweep and (wear is None or wear.committed):
                    current=self._attack_state(attacker,fighter);state=current[6]
                    height=source_motion._solvers[state.pose].height if state is not None else f32(1.8)
                    after=(current,height)
                    sweep_plan=(self._collect_sweep(attacker,target),after)
            kwargs={} if entity else dict(blocking_amount=raw_amount,
                                         impact_strength=None if self.knockback==.4 else self.knockback,impact_steps=extra_steps)
            dmg_type='minecraft:mace_smash' if is_mace_smash else 'minecraft:player_attack'
            if sprint:await self._sound(attacker,'knockback')
            with AttackBreach(breach_lvl):
                result=await provider.damage(target,amount,damage_type=dmg_type,attacker=attacker,guard=guard,on_commit=committed,**kwargs)
            finished=True
            if result and is_mace_smash and source_motion is not None:
                source_motion.reset_fall_distance(attacker)
                if wind_burst_lvl>0:
                    bounce_vy=min(3.5,0.49*(1+wind_burst_lvl))
                    await source_motion.set_velocity(attacker,(0.,bounce_vy,0.))
                if self.entities is not None:
                    tx,ty,tz=target.position
                    for other in tuple(self.entities._entities.values()):
                        if other.instance is not target.instance or other is target or other.dead:continue
                        dx,dz=other.position[0]-tx,other.position[2]-tz
                        d=math.hypot(dx,other.position[1]-ty,dz)
                        if 0.01<d<=3.5 and target_physics is not None and target_physics.tracked(other):
                            target_physics.knockback(other,(dx,dz),strength=max(0.2,0.7*(1.-d/3.5)))
                sname='minecraft:item.mace.smash_ground_heavy' if mace_fall>5. else 'minecraft:item.mace.smash_ground'
                snd=NamedSound(sname,7,target.position,1.,1.)
                for p in tuple(target.instance.players):
                    if p.connection.play_joined and not p.connection.closing and sum((a-b)**2 for a,b in zip(p.position,target.position))<16**2:
                        await self.vitals._send(p,snd)
            if result and not entity and not native_impulse and self._active and self.vitals.can_act(target) and (self.knockback or extra):
                x,_,z=attacker.position;tx,_,tz=target.position
                dx,dz=tx-x,tz-z;length=math.hypot(dx,dz)
                if length<1e-8:
                    yaw=math.radians(attacker.rotation[0]);dx,dz=-math.sin(yaw),math.cos(yaw);length=1.
                value=(dx/length*self.knockback,.4 if target.on_ground else .1,dz/length*self.knockback)
                if extra:
                    from ..world.knockback import knockback
                    value=knockback(value,direction,extra,target.on_ground,0.,self.rng)
                packet=EntityVelocity(target.entity_id,value)
                await self.vitals._send(target,packet)
                if self.server.events.has(PlayerEntityEvent):await self.server.events.emit(PlayerEntityEvent(target,(packet,),self.vitals.write_timeout))
            return result
        finally:
            try:
                try:
                    if stopped and publication_valid():
                        await self.server.events.emit(PlayerSprintEvent(attacker,False,lambda:publication_valid() and not fighter.sprinting))
                finally:
                    try:
                        if did_commit and sweep_plan is not None:
                            targets,after=sweep_plan
                            def sweep_guard():
                                return (self._active and attacker.instance is after[0][0] and attacker.movement_epoch==after[0][4]
                                        and not attacker.connection.closing)
                            did_sweep,sweep_error=await self._perform_sweep(attacker,target,targets,item,profile,f32(base*damage_scale(charge)),charge,after,sweep_guard)
                    finally:
                        try:
                            if publication_valid() and (did_commit or finished):
                                if did_commit:
                                    if not did_sweep:await self._sound(attacker,'crit' if critical else 'strong' if strong else 'weak')
                                    packets=(() if not critical else (EntityAnimation(target.entity_id,self._melee['critical_animation']),))
                                    if magic_bonus>0:packets+=(EntityAnimation(target.entity_id,self._melee['enchanted_animation']),)
                                    if packets:await self.vitals._entity(attacker,packets)
                                else:await self._sound(attacker,'nodamage')
                        finally:
                            try:
                                if burn is not None:await burn.publish()
                            finally:
                                if wear is not None:await wear.publish()
                if sweep_error is not None:raise sweep_error
            finally:
                if burn is not None:burn.abort()
                fighter.busy=False

    async def on_packet(self,event):
        if event.cancelled or not self._active or event.connection.state is not State.PLAY or not event.connection.play_joined:return
        if isinstance(event.packet,(PlayerInput,PlayerAction)):
            player=event.connection.play.player
            if isinstance(event.packet,PlayerAction) and (event.packet.entity_id!=player.entity_id or event.packet.action not in (PlayerAction.START_SPRINTING,PlayerAction.STOP_SPRINTING)):return
            fighter=self._fighter(player)
            if fighter is None:await player.disconnect('Combat player capacity reached');return
            if isinstance(event.packet,PlayerInput):fighter.crouching=bool(event.packet.inputs&32)
            elif event.packet.entity_id==player.entity_id and event.packet.action in (PlayerAction.START_SPRINTING,PlayerAction.STOP_SPRINTING):
                fighter.sprinting=event.packet.action==PlayerAction.START_SPRINTING
        if isinstance(event.packet,Attack):
            event.cancelled=True
            target=self.vitals._by_id.get(event.packet.entity_id)
            if target is None and self.entities is not None:target=self.entities.get(event.packet.entity_id)
            if target is not None:await self.attack(event.connection.play.player,target)

    def on_flight(self,event):
        if not self._active:return
        fighter=self._fighter(event.player)
        if fighter is not None:fighter.flying=bool(event.flying)

    def on_game_mode(self,event):
        if not self._active or event.game_mode in (1,3):return
        fighter=self._fighter(event.player)
        if fighter is not None:fighter.flying=False

    def on_sprint(self,event):
        if not self._active or event.player.connection.server is not self.server or not self.vitals.can_act(event.player) or (event.guard is not None and not event.guard()):return
        fighter=self._fighter(event.player)
        if fighter is not None:fighter.sprinting=bool(event.sprinting)
