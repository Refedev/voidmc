"""Opt-in player block collision, verified support and landing damage.

No tick, task or retained block cache. This validates reported displacement;
it is not a complete native travel/flight or speed anti-cheat implementation.
"""
import json
import math
from pathlib import Path
import struct
import random

from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PlayerMotionEvent,PlayerPositionEvent,
    PacketReceiveEvent,PlayerFlightEvent,PlayerGameModeChangedEvent,PlayerDeathEvent,PlayerWorldResetEvent,PlayerRespawnedEvent,PlayerSprintEvent)
from ..game_data import game_data
from ..enchantments import landing_data
from ..protocol.state import State
from ..protocol.packets.gameplay import PlayerInput,PlayerAction
from ..protocol.packets.play import ClientTickEnd
from ..world.player_collision import PlayerCollision
from ..world.landing import supporting_block,landing_damage
from ..world.knockback import knockback,knockback_data
from ..world.experience import f32
from ..world.physics_blocks import is_climbable, is_lava, is_water, stuck_multiplier
from .player_impulse import PlayerImpulse

_WATER_HEIGHTS=tuple(f32((8-(level&7) if level<8 else 8)/9) for level in range(16))


class _Motion:
    __slots__=('instance','position','fall','crouching','sprinting','flying','pose','revision','epoch','velocity','known','received_movement')
    def __init__(self,player):
        self.instance,self.position=player.instance,player.position
        self.fall=0.;self.crouching=self.sprinting=self.flying=False
        self.pose='standing';self.revision=0
        self.epoch=player.movement_epoch
        self.velocity=(0.,0.,0.)
        self.known=(0.,0.,0.);self.received_movement=False


class PlayerMotionModule:
    def __init__(self,vitals=None,*,effects=None,attributes=None,equipment=None,knockback_resistance=None,rng=None,max_players=1024,max_distance=10.,max_cells=2048,max_boxes=512):
        if type(max_players) is not int or not 1<=max_players<=4096:raise ValueError('max_players must be 1..4096')
        if not math.isfinite(max_distance) or not 0<max_distance<=16:raise ValueError('max_distance must be in (0,16]')
        if type(max_cells) is not int or not 64<=max_cells<=4096:raise ValueError('max_cells must be 64..4096')
        if type(max_boxes) is not int or not 16<=max_boxes<=1024:raise ValueError('max_boxes must be 16..1024')
        self.vitals,self.max_players,self.max_distance=vitals,max_players,max_distance
        self.max_cells,self.max_boxes=max_cells,max_boxes
        if attributes is not None and not callable(attributes):raise TypeError('attributes must be a synchronous fall-base resolver')
        self.effects,self._attributes=effects,attributes;self._landing=None
        self.equipment,self._knockback_resistance=equipment,knockback_resistance
        if equipment is not None and not callable(equipment):raise TypeError('equipment must be callable')
        if knockback_resistance is not None and not callable(knockback_resistance):raise TypeError('resistance must be callable')
        self.rng=random.Random() if rng is None else rng
        self.server=self._context=None;self._active=False;self._states={};self._solvers={}
        self.rejections=self.limit_hits=0;self.data=None;self._fluid=None

    def setup(self,context):
        if self._active or getattr(context.server,'_player_motion',None) is not None:raise ValueError('player movement already installed')
        if self.vitals is not None and (not self.vitals._active or self.vitals.server is not context.server):
            raise ValueError('vitals must be installed on the same server first')
        if self.effects is not None and (not self.effects._active or self.effects.vitals is not self.vitals):
            raise ValueError('install matching effects first')
        self.server,self._context,self._active=context.server,context,True
        context.server._player_motion=self;context.add_cleanup(self._clear)
        self.data=json.loads((Path(__file__).parents[1]/'data/movement.json').read_text(encoding='utf-8'))
        self._fluid=game_data()
        self._landing=landing_data()
        self._knockback=knockback_data()
        self._solvers={name:PlayerCollision(*dimensions,max_cells=self.max_cells,max_boxes=self.max_boxes)
                       for name,dimensions in self.data['poses'].items()
                       if name in ('standing','crouching','swimming','fall_flying','spin_attack')}
        if self.vitals is not None:context.add_cleanup(self.vitals._context.add_async_cleanup(context.aclose))
        if self.effects is not None:context.add_cleanup(self.effects._context.add_async_cleanup(context.aclose))
        context.on(PlayerJoinEvent,self.on_join,priority=20)
        context.on(PlayerLeaveEvent,lambda e:self._states.pop(e.player,None))
        for kind in (PlayerDeathEvent,PlayerWorldResetEvent,PlayerRespawnedEvent):
            context.on(kind,lambda e:self._states.pop(e.player,None),priority=-40)
        context.on(PlayerMotionEvent,self.on_motion,priority=100)
        context.on(PlayerPositionEvent,self.on_position,priority=-40)
        context.on(PlayerFlightEvent,self.on_flight)
        context.on(PlayerGameModeChangedEvent,self.on_game_mode)
        context.on(PacketReceiveEvent,self.on_input,priority=-60)
        context.on(PlayerSprintEvent,self.on_sprint,priority=-60)

    def _clear(self):
        if getattr(self.server,'_player_motion',None) is self:del self.server._player_motion
        self._active=False;self._states.clear();self._solvers.clear();self.server=None

    def _ensure(self,player):
        if not self._active or player.connection.server is not self.server or not player.can_interact:return None
        state=self._states.get(player)
        if state is None:
            if len(self._states)>=self.max_players:self.limit_hits+=1;return None
            state=self._states[player]=_Motion(player)
        if state.instance is not player.instance or state.epoch!=player.movement_epoch:
            state.instance,state.position,state.fall=player.instance,player.position,0.;state.revision+=1
            state.epoch=player.movement_epoch
            state.velocity=(0.,0.,0.)
            state.known=(0.,0.,0.);state.received_movement=False
        return state

    async def on_join(self,event):
        if self._ensure(event.player) is None and event.player.can_interact:
            await event.player.disconnect('Player movement capacity reached')

    def on_input(self,event):
        if event.cancelled or event.connection.state is not State.PLAY or not event.connection.play_joined:return
        if isinstance(event.packet,PlayerInput):
            state=self._ensure(event.connection.play.player)
            if state is not None:state.crouching=bool(event.packet.inputs&32)
        elif isinstance(event.packet,PlayerAction):
            player=event.connection.play.player;packet=event.packet
            if packet.entity_id==player.entity_id and packet.action in (PlayerAction.START_SPRINTING,PlayerAction.STOP_SPRINTING):
                state=self._ensure(player)
                if state is not None:state.sprinting=packet.action==PlayerAction.START_SPRINTING
        elif isinstance(event.packet,ClientTickEnd):
            state=self._ensure(event.connection.play.player)
            if state is not None:
                if not state.received_movement:state.known=(0.,0.,0.)
                state.received_movement=False

    def on_flight(self,event):
        state=self._ensure(event.player)
        if state is not None:state.flying=bool(event.flying);state.fall=0.;state.revision+=1

    def on_game_mode(self,event):
        if event.game_mode in (1,3):return
        state=self._states.get(event.player)
        if state is not None:state.flying=False;state.fall=0.;state.revision+=1

    def on_sprint(self,event):
        if event.guard is not None and not event.guard():return
        state=self._ensure(event.player)
        if state is not None:state.sprinting=bool(event.sprinting)

    def fall_distance(self,player):
        state=self._ensure(player) if player in self._states else None
        return state.fall if state is not None else 0.

    def velocity(self,player):
        """Server impulse vector; accepted position deltas are not velocity."""
        state=self._ensure(player)
        return state.velocity if state is not None else (0.,0.,0.)

    def known_movement(self,player):
        """26.1's separately reported movement, reset by an empty client tick."""
        state=self._ensure(player)
        return state.known if state is not None else (0.,0.,0.)

    def resistance(self,player):
        value=self._knockback_resistance(player) if self._knockback_resistance is not None else 0.
        if not math.isfinite(value) or not 0<=value<=1:raise ValueError('knockback resistance must be 0..1')
        if self.equipment is not None:
            equipment=tuple(self.equipment(player))
            if len(equipment)!=6:raise ValueError('equipment must contain six canonical slots')
            for slot,item in enumerate(equipment):
                if item is not None:
                    for mask,amount in self._knockback['gear'].get(item.item_id,()):
                        if mask&(1<<slot):value+=amount
        return min(1.,max(0.,value))

    def prepare_impulse(self,player,steps,*,owner=True,trackers=True,restore=False):
        if not isinstance(steps,(tuple,list)) or len(steps)>4:raise ValueError('at most four impulse steps required')
        for direction,strength in steps:
            if (len(direction)!=2 or not all(math.isfinite(v) for v in direction) or
                not math.isfinite(strength) or not 0<=strength<=2):raise ValueError('invalid impulse step')
        if self.vitals is None or not self.vitals.can_act(player):return None
        state=self._ensure(player)
        if state is None:return None
        value=state.velocity;resistance=self.resistance(player)
        for direction,strength in steps:
            value=knockback(value,direction,strength,player.on_ground,resistance,self.rng)
        if value==state.velocity:return None
        return PlayerImpulse(self,player,state,value,owner=owner,trackers=trackers,restore=restore,resistance=resistance)

    def prepare_damage_impulse(self,player,kind,attacker,direct,position,*,fresh,blocked=False,strength=None,extra_steps=(),restore_override=None):
        from ..player import Player
        from .entities import LivingEntity
        source=direct if direct is not None else attacker
        steps=[];projectile=kind in self._knockback['projectiles']
        if projectile and getattr(source,'is_projectile',False) and self.vitals._valid_attacker(source,player.instance):
            state=self._ensure(player)
            if state is None:return None
            resistance=self.resistance(player);value=state.velocity
            vx,_,vz=source.velocity
            if fresh:
                value=knockback(value,(-vx,-vz),self._knockback['damage_strength'],player.on_ground,resistance,self.rng)
            punch=0 if blocked else getattr(source,'punch',0)
            length=math.hypot(vx,vz);extra=punch*.6*(1-resistance)
            if extra and length>=1e-4:
                value=(value[0]+vx/length*extra,value[1]+.1,value[2]+vz/length*extra)
            if value==state.velocity:return None
            return PlayerImpulse(self,player,state,value,owner=fresh and not blocked,trackers=True,resistance=resistance)
        if blocked and not projectile and isinstance(source,(Player,LivingEntity)):
            if source.instance is player.instance and self.vitals._valid_attacker(source,player.instance):
                steps.append(((source.position[0]-player.position[0],source.position[2]-player.position[2]),
                              self._knockback['blocking_strength']))
        if fresh and not projectile and kind not in self._knockback['no_knockback']:
            point=position if position is not None else source.position if source is not None else player.position
            steps.append(((point[0]-player.position[0],point[2]-player.position[2]),
                          self._knockback['damage_strength'] if strength is None else strength))
        if not blocked:steps.extend(extra_steps)
        if not steps:return None
        player_attack=kind=='minecraft:player_attack' and isinstance(attacker,Player)
        restore=not blocked and fresh and player_attack
        if not blocked and restore_override is not None:restore=bool(restore_override) and fresh
        return self.prepare_impulse(player,steps,owner=not blocked and (fresh or not player_attack),trackers=not restore,restore=restore)

    async def set_velocity(self,player,value):
        """Publish an application-owned impulse; no autonomous travel/tick."""
        value=tuple(value)
        if len(value)!=3 or not all(math.isfinite(v) and abs(v)<=4 for v in value):
            raise ValueError('velocity requires three finite values in -4..4')
        if self.vitals is None or not self.vitals.can_act(player):return False
        state=self._ensure(player)
        if state is None:return False
        plan=PlayerImpulse(self,player,state,value)
        if not plan.commit():return False
        await plan.publish();return True

    def fall_attributes(self,player):
        """Effective server fall bases (safe distance, multiplier), with Jump Boost.

        An optional pure synchronous resolver supplies the two base attributes.
        This policy does not publish a full player attribute/gear system.
        """
        rows=self._landing['attributes'];keys=('minecraft:safe_fall_distance','minecraft:fall_damage_multiplier')
        values=tuple(self._attributes(player)) if self._attributes is not None else tuple(rows[k][0] for k in keys)
        if len(values)!=2 or any(not math.isfinite(v) or not rows[k][1]<=v<=rows[k][2] for k,v in zip(keys,values)):
            raise ValueError('fall attributes outside native limits')
        level=self.effects.level(player,'jump_boost') if self.effects is not None else 0
        safe=min(rows[keys[0]][2],values[0]+level*self._landing['jump_boost'][0][keys[0]][1])
        return safe,values[1]

    def _water(self,player,position,height):
        # Small body-only query. Waterlogged states share the native fluid flag.
        instance=player.instance;x,y,z=position;r=self._solvers['standing'].width/2
        data=self._solvers['standing'].data;bottom=y+.001;top=instance.encoder.min_y+instance.encoder.height
        for by in range(math.floor(bottom),math.ceil(y+height-.001)):
            if not instance.encoder.min_y<=by<instance.encoder.min_y+instance.encoder.height:continue
            for bz in range(math.floor(z-r+.001),math.ceil(z+r-.001)):
                for bx in range(math.floor(x-r+.001),math.ceil(x+r-.001)):
                    if abs(bx)>=30000000 or abs(bz)>=30000000:continue
                    value=instance.get_block(bx,by,bz)
                    if not self._fluid.fluid(value):continue
                    block=data.block(value)
                    if block.name=='lava':continue
                    above=instance.get_block(bx,by+1,bz) if by+1<top else 0
                    full=self._fluid.fluid(above) and data.block(above).name!='lava'
                    level=int(block.properties(value).get('level',0)) if block.name=='water' else 0
                    surface=1. if full else _WATER_HEIGHTS[level]
                    if by+surface>=bottom:return True
        return False

    def _body_fall_effect(self, player, position, height):
        instance = player.instance
        x, y, z = position
        r = self._solvers['standing'].width / 2
        data = self._solvers['standing'].data
        enc = instance.encoder
        bottom = max(enc.min_y, math.floor(y + .001))
        top = min(enc.min_y + enc.height - 1, math.floor(y + height - .001))
        saw_lava = False
        for by in range(bottom, top + 1):
            for bz in range(math.floor(z - r + .001), math.floor(z + r - .001) + 1):
                for bx in range(math.floor(x - r + .001), math.floor(x + r - .001) + 1):
                    if abs(bx) >= 30000000 or abs(bz) >= 30000000:
                        continue
                    st = instance.get_block(bx, by, bz)
                    if not st:
                        continue
                    if is_water(data, st) or is_climbable(data, st) or stuck_multiplier(data, st) is not None:
                        return 'reset'
                    if is_lava(data, st):
                        saw_lava = True
        return 'halve' if saw_lava else None

    def _piston_solver(self, player):
        state = self._ensure(player)
        return self._solvers[state.pose] if state is not None else None

    async def _piston_displace(self, player, world, epoch, previous, point, grounded):
        if (not self._active or player.position != previous or player.instance is not world
                or player.movement_epoch != epoch or player.game_mode == 3 or not player.can_interact):
            return
        handler = player._handler
        try:
            await handler._teleport(*point, *player.rotation, reset_movement=False, motion_on_ground=grounded,
                                    preserve_velocity=True)
        except (ConnectionError, OSError, TimeoutError):
            await player.connection.close()
        else:
            await handler._update_chunks()

    def reset_fall_distance(self,player):
        state=self._states.get(player)
        if state is not None:state.fall=0.;state.revision+=1

    def _wearing_leather_boots(self,player):
        if self.equipment is None:return False
        boots=self.equipment(player)[2]
        if boots is None:return False
        try:return boots.item_id==self._fluid.item_id('leather_boots')
        except ValueError:return False

    def _on_powder_snow_top(self,player,position):
        x,y,z=position;r=self._solvers['standing'].width/2;enc=player.instance.encoder
        by=math.floor(y-0.01)
        if not enc.min_y<=by<enc.min_y+enc.height:return False
        if abs(y-(by+1.0))>0.125:return False
        data=self._solvers['standing'].data
        for bz in range(math.floor(z-r+.001),math.floor(z+r-.001)+1):
            for bx in range(math.floor(x-r+.001),math.floor(x+r-.001)+1):
                if abs(bx)>=30000000 or abs(bz)>=30000000:continue
                st=player.instance.get_block(bx,by,bz)
                if st and data.block(st).name=='powder_snow':return True
        return False

    def on_motion(self,event):
        if event.cancelled:return
        player=event.player;state=self._ensure(player)
        if state is None:event.cancelled=True;return
        if player.game_mode==3:return
        max_dist=self.max_distance
        sg=getattr(self.server,'_special_gear',None)
        gliding=sg is not None and sg._active and sg.is_fall_flying(player)
        spinning=sg is not None and sg._active and sg.is_spin_attacking(player)
        if gliding or spinning:max_dist=max(max_dist,32.)
        if self.effects is not None and self.effects._active:
            speed_lvl=self.effects.level(player,'speed')
            if speed_lvl>0:max_dist=min(40.,max_dist*(1.+.2*speed_lvl))
        if sum((b-a)**2 for a,b in zip(event.previous,event.position))>max_dist**2:
            self.rejections+=1;event.cancelled=True;return
        r=self._solvers['standing'].width/2
        for cz in range(math.floor(min(event.previous[2],event.position[2])-r)//16,
                        math.floor(max(event.previous[2],event.position[2])+r)//16+1):
            for cx in range(math.floor(min(event.previous[0],event.position[0])-r)//16,
                            math.floor(max(event.previous[0],event.position[0])+r)//16+1):
                if not player.has_chunk(cx,cz):
                    self.rejections+=1;event.cancelled=True;return
        cache={}
        try:
            pose='fall_flying' if gliding else 'spin_attack' if spinning else ('crouching' if state.crouching else 'standing')
            probe_y=event.previous[1]+(.4 if state.pose=='swimming' else 1.5)
            if not (gliding or spinning) and state.sprinting and self._water(player,(event.previous[0],probe_y,event.previous[2]),.1):pose='swimming'
            # A low ceiling may keep a previously crouched/crawling body small.
            solver=self._solvers[pose]
            if not solver.clear(player.instance,solver.body(event.previous),cache):
                for fallback in ('crouching','swimming'):
                    candidate=self._solvers[fallback]
                    if candidate.clear(player.instance,candidate.body(event.previous),cache):solver=candidate;pose=fallback;break
            valid,ground,_=solver.check(player.instance,event.previous,event.position,cache)
            if not valid:self.rejections+=1;event.cancelled=True;return
            if not ground and self._wearing_leather_boots(player) and self._on_powder_snow_top(player,event.position):
                ground=True
            state.pose=pose;event.on_ground=ground
        finally:cache.clear()

    async def on_position(self,event):
        player=event.player;state=self._ensure(player)
        if state is None:return
        old=state.position;state.position=player.position;state.revision+=1
        if event.teleported:
            if event.reset_movement:state.fall=0.
            return
        if event.reset_movement:
            state.known=tuple(b-a for a,b in zip(old,player.position)) if old!=player.position else (0.,0.,0.)
            state.received_movement=True
        if player.game_mode==3 or state.flying:
            state.fall=0.;return
        sg=getattr(self.server,'_special_gear',None)
        if sg is not None and sg._active and sg.is_fall_flying(player):
            if player.position[1]-old[1]>-0.5:
                state.fall=0.;return
        if self.effects is not None and self.effects._active:
            if self.effects.level(player,'slow_falling')>0 or self.effects.level(player,'levitation')>0:
                state.fall=0.;return
        solver=self._solvers[state.pose]
        fall_eff=self._body_fall_effect(player,player.position,solver.height)
        if fall_eff=='reset':state.fall=0.;return
        if fall_eff=='halve':state.fall*=.5
        dy=player.position[1]-old[1]
        if dy<0:state.fall-=struct.unpack('>f',struct.pack('>f',dy))[0]
        if not player.on_ground:return
        distance=state.fall;state.fall=0.
        if distance<=0 or player.game_mode==1:return
        support=supporting_block(solver,player.instance,player.position)
        if support is None:return
        block_position,block_state=support;attributes=self.fall_attributes(player)
        amount,kind=landing_damage(solver.data,block_state,distance,*attributes)
        if not amount or self.vitals is None:return
        revision=state.revision;position=player.position;instance=player.instance;epoch=player.movement_epoch
        guard=lambda:(self._active and self._states.get(player) is state and state.revision==revision and
                      player.instance is instance and player.position==position and player.movement_epoch==epoch and
                      instance.get_block(*block_position)==block_state and self.fall_attributes(player)==attributes)
        await self.vitals.damage(player,min(1024,amount),damage_type=kind,guard=guard)
