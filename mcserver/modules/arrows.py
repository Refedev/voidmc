"""Bounded arrows: flight, shape hits, ACK-aware replication and pickup.

No idle world tick. One worker serves active flight and embedded-arrow deadlines.
Owners are entity IDs; an arrow never retains a disconnected player's connection.
"""
import asyncio
from collections import deque
import math
import random
import time
import uuid

from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PlayerWorldResetEvent,PlayerViewEvent,
                      PlayerPositionEvent,InventoryChangeEvent,BlocksChangedEvent,ItemPickupEvent,
                      )
from ..protocol.packets.entities import SpawnEntity,EntityPositionSync,EntityMetadata,angle_byte
from ..protocol.packets.effects import NamedSound
from ..world.arrow_physics import bow_data,arrow_rotation,arrow_damage,collision_margin,crosses_water,ArrowContext,ArrowCollision
from ..world.experience import f32
from ..game_data import game_data
from ..potions import INVERTED_HEALING, POTION_CONTENTS, arrow_contents, potion_effects
from .inventory import snapshot,copy_inventory
from .entity_replication import EntityReplication,_WRITER
from .entities import LivingEntity,living_entity_types
from ..gamerules import world_game_rule
from .damage_sources import scaled_mob_damage

ZERO=(0.,0.,0.)
# None keeps ordinary arrows' original wire layout. A previously lit arrow
# needs an explicit zero so current viewers can clear its shared fire flag.
PAYLOADS={fire:tuple((critical,ground,fire) for ground in (False,True) for critical in (0,1))
          for fire in (None,0,1)}

class Arrow:
    __slots__=('entity_id','uuid','instance','_owner','owner_id','_stack','pickup','weapon','base_damage','punch',
               'x','y','z','vx','vy','vz','rotation','critical','in_ground','water','left_owner','age',
               'alive','busy','picking','key','last_step','ready_at','expires_at','ready_checked','ground_dirty',
               'serial','taken_by','taken_count','revision','_payload')
    is_projectile=True
    on_ground=False
    def __init__(self,module,instance,position,velocity,owner_id,stack,weapon,base,punch,critical,pickup,color,now,*,flame=False):
        self.entity_id=module.server.next_entity_id()
        if not 0<self.entity_id<2147483647:raise OverflowError('arrow entity ID exhausted')
        self.uuid=uuid.uuid4();self.instance=instance;self._owner=module
        self.owner_id,self._stack,self.weapon=owner_id,stack,weapon
        self.base_damage,self.punch=base,punch
        self.x,self.y,self.z=position;self.vx,self.vy,self.vz=velocity;self.rotation=arrow_rotation(velocity)
        self.critical,self.in_ground=critical,False;self._payload=PAYLOADS[1 if flame else None][int(critical)]
        if color is not None:self._payload+=(color,)
        self.water=self.left_owner=False;self.age=0;self.alive=True;self.busy=self.picking=False;self.key=None
        self.last_step=now;self.ready_at=self.expires_at=math.inf;self.ready_checked=self.ground_dirty=False
        self.serial=0;self.taken_by=None;self.taken_count=0;self.revision=0
        self.pickup=pickup
    @property
    def stack(self):return self._stack
    @property
    def position(self):return self.x,self.y,self.z
    @property
    def velocity(self):return self.vx,self.vy,self.vz
    @property
    def payload(self):return self._payload
    @property
    def burning(self):return self._payload[2]==1
    def _appearance(self,fire):
        base=PAYLOADS[fire][2*self.in_ground+int(self.critical)]
        self._payload=base if len(self._payload)==3 else base+(self._payload[3],)
    @property
    def can_interact(self):return self._owner.contains(self)


class ArrowReservation:
    __slots__=('module','spec','epoch','done','arrow','fire')
    def __init__(self,module,spec,fire):
        self.fire=fire
        self.module,self.spec,self.epoch=module,spec,module._epoch;self.done=False;self.arrow=None
    def valid(self):
        return (not self.done and self.module._active and self.module._epoch==self.epoch
                and (self.fire is None or self.fire is self.module.fire_service()))
    def commit(self):
        if not self.valid():raise RuntimeError('arrow reservation is no longer valid')
        m=self.module
        if self.fire is not None:m._watch_fire(self.fire)
        self.arrow=Arrow(m,*self.spec,m.clock(),flame=self.fire is not None);m._reserved-=1;self.done=True
        m._items[self.arrow.entity_id]=self.arrow
        m._order.append(self.arrow.entity_id);m._index(self.arrow);m._scene_version+=1;m._watch();m._wake.set();m._ensure_worker()
        return self.arrow
    def abort(self):
        if not self.done:
            if self.module._epoch==self.epoch:self.module._reserved-=1
            self.done=True
    async def publish(self):
        if self.arrow is not None:await self.module.refresh(instance=self.arrow.instance)


class ArrowsModule(EntityReplication):
    def __init__(self,inventory,vitals,*,entities=None,max_arrows=128,max_visible=64,max_players=1024,
                 max_steps=32,work_ms=3.,auto_tick=True,write_timeout=.25,rng=None,can_light=None):
        for name,value,limit in (('arrows',max_arrows,4096),('visible',max_visible,4096),('players',max_players,4096),('steps',max_steps,512)):
            if type(value) is not int or not 1<=value<=limit:raise ValueError('invalid '+name+' limit')
        if not math.isfinite(work_ms) or not 0<work_ms<=100 or not math.isfinite(write_timeout) or write_timeout<=0:raise ValueError('invalid arrow timing')
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.vitals,self.entities=vitals,entities
        if can_light is not None and not callable(can_light):raise ValueError('can_light must be callable')
        self.can_light=can_light;self._detach_fire=None
        self.max_items,self.max_visible,self.max_players=max_arrows,max_visible,max_players
        self.max_steps,self.work_seconds=max_steps,work_ms/1000
        self.auto_tick,self.write_timeout,self.clock=bool(auto_tick),write_timeout,vitals.clock
        self.rng=random.Random() if rng is None else rng
        self._items={};self._cells={};self._viewers={};self._players={};self._player_cells={};self._watchers=[]
        self._order=deque();self._reserved=0;self._epoch=0;self._scene_version=0
        self._active=False;self._context=self.server=None;self._worker=self._timer=None;self._wake=asyncio.Event()
        self._ticking=False;self.worker_error=None;self._data=self.collision=self.basic=None
    def setup(self,context):
        parent=self.inventory._context
        if (self._context is not None or parent is None or parent._closed or parent.server is not context.server
            or not self.vitals._active or self.vitals.server is not context.server):raise ValueError('install matching inventory and vitals first')
        if self.entities is not None and (not self.entities._active or self.entities.server is not context.server):raise ValueError('install matching living entities first')
        if getattr(self.inventory,'_arrow_service',None) is not None:raise ValueError('arrow provider already installed')
        self._data=bow_data();self.collision=ArrowCollision();self.basic=game_data()
        self._tipped_item=self.basic.item_id('tipped_arrow')
        self._spectral_item=self.basic.item_id('spectral_arrow')
        self._valid_arrow_items=frozenset((self._data['arrow_item'],self._tipped_item,self._spectral_item))
        self._actor_radius=max((v.width/2 for v in living_entity_types().values()),default=.3) if self.entities is not None else .3
        self._active=True;self._context=context;self.server=context.server;self._epoch+=1;self.inventory._arrow_service=self
        context.add_async_cleanup(self.close);context.add_cleanup(self._clear)
        for provider in (parent,self.vitals._context,*((self.entities._context,) if self.entities is not None else ())):
            context.add_cleanup(provider.add_async_cleanup(context.aclose))
        context.on(PlayerLeaveEvent,self.on_leave);context.on(PlayerWorldResetEvent,self.on_world_reset)
    def _clear(self):
        self._active=False
        if getattr(self.inventory,'_arrow_service',None) is self:del self.inventory._arrow_service
    @property
    def arrows(self):return tuple(self._items.values())
    def contains(self,arrow):return self._active and arrow.alive and self._items.get(arrow.entity_id) is arrow
    def _live(self,player):return player.connection.play_joined and not player.connection.closing
    def fire_service(self):
        fire=getattr(self.vitals,'_fire_service',None)
        return fire if fire is not None and fire._active and not fire._context._closed else None
    def _watch_fire(self,fire):
        if self._detach_fire is None:self._detach_fire=fire._context.add_async_cleanup(self._extinguish_all)
    async def _extinguish_all(self):
        self._detach_fire=None
        changed=False
        for arrow in self._items.values():
            if arrow.burning:
                arrow._appearance(0);arrow.revision+=1;changed=True
        if changed:
            self._scene_version+=1
            await self.refresh()
    def reserve(self,instance,position,velocity,*,owner=None,stack=None,weapon=None,base_damage=2.,punch=0,critical=False,pickup='allowed',flame=False):
        if not self._active:raise RuntimeError('arrow provider is not installed')
        position,velocity=tuple(position),tuple(velocity)
        if self.server.instances.get(instance.name) is not instance:raise ValueError('instance does not belong to this server')
        if len(position)!=3 or not all(math.isfinite(v) and abs(v)<30000000 for v in position):raise ValueError('finite in-bounds arrow position required')
        if len(velocity)!=3 or not all(math.isfinite(v) for v in velocity) or sum(v*v for v in velocity)>32**2:raise ValueError('arrow speed must not exceed 32 blocks/tick')
        if not math.isfinite(base_damage) or not 0<=base_damage<=1024 or type(punch) is not int or not 0<=punch<=2:raise ValueError('unsupported arrow damage/punch')
        if pickup not in ('allowed','creative_only','disallowed'):raise ValueError('invalid arrow pickup policy')
        fire=self.fire_service() if flame else None
        if flame and fire is None:raise ValueError('flaming arrows require a fire provider')
        stack=self.inventory.item('arrow') if stack is None else stack
        if stack.item_id not in self._valid_arrow_items or stack.count!=1 or not self.inventory.data.valid_item(stack):raise ValueError('one canonical arrow required')
        color=None
        if stack.item_id==self._tipped_item and (pot:=stack._component(POTION_CONTENTS)) is not None:
            effects,color=arrow_contents(pot)
            if len(effects)>40 or any(row[2]<-1 for row in effects):
                raise ValueError('unsupported tipped arrow effects')
        if owner is not None and not self.vitals._valid_attacker(owner,instance):raise ValueError('invalid arrow owner')
        if len(self._items)+self._reserved>=self.max_items:raise MemoryError('arrow capacity reached')
        if sum(len(w.players) for w in self.server.instances.values())>self.max_players:raise MemoryError('arrow player-index capacity reached')
        self._reserved+=1
        return ArrowReservation(self,(instance,position,velocity,owner.entity_id if owner is not None else 0,stack,weapon,float(base_damage),punch,bool(critical),pickup,color),fire)
    async def spawn(self,*args,**kwargs):
        lease=self.reserve(*args,**kwargs)
        try:arrow=lease.commit();await lease.publish();return arrow
        finally:lease.abort()
    def owner(self,arrow):
        entry=self._players.get(arrow.owner_id)
        if entry is not None and entry[0].instance is arrow.instance and self._live(entry[0]):return entry[0]
        entity=self.entities.get(arrow.owner_id) if self.entities is not None else None
        return entity if entity is not None and entity.instance is arrow.instance and self.entities.contains(entity) and not entity.dead else None
    def _index(self,arrow):
        key=(arrow.instance,math.floor(arrow.x)//4,math.floor(arrow.y)//4,math.floor(arrow.z)//4)
        if key!=arrow.key:
            self._unindex(arrow);self._cells.setdefault(key,set()).add(arrow.entity_id);arrow.key=key
        if (contact:=getattr(self,'_redstone_contact',None)) is not None:contact(arrow)
    def _unindex(self,arrow):
        if arrow.key is not None:
            cell=self._cells.get(arrow.key)
            if cell is not None:
                cell.discard(arrow.entity_id)
                if not cell:self._cells.pop(arrow.key,None)
            arrow.key=None
    def _track_player(self,player):
        key=(player.instance,math.floor(player.position[0])//16,math.floor(player.position[2])//16)
        old=self._players.get(player.entity_id)
        if old is not None and old==(player,key):return True
        if old is None and len(self._players)>=self.max_players:return False
        self._forget_player(player.entity_id);self._players[player.entity_id]=(player,key)
        self._player_cells.setdefault(key,set()).add(player.entity_id);return True
    def _forget_player(self,identity):
        old=self._players.pop(identity,None)
        if old is not None:
            cell=self._player_cells.get(old[1])
            if cell is not None:
                cell.discard(identity)
                if not cell:self._player_cells.pop(old[1],None)
    def _watch(self):
        if self._active and self._items and not self._watchers:
            for world in self.server.instances.values():
                for p in world.players:self._track_player(p)
            for kind,callback in ((PlayerJoinEvent,self.on_view),(PlayerViewEvent,self.on_view),
                                  (PlayerPositionEvent,self.on_position),(InventoryChangeEvent,self.on_inventory),
                                  (BlocksChangedEvent,self.on_blocks)):
                self._watchers.append(self.server.events.on(kind,callback))
        elif not self._active or not self._items:self._unwatch()
    def _unwatch(self):
        for remove in self._watchers:remove()
        self._watchers.clear();self._players.clear();self._player_cells.clear()
    def _retire(self,arrow):
        if not arrow.alive:return
        arrow.alive=False;arrow.revision+=1;self._unindex(arrow);self._items.pop(arrow.entity_id,None)
        try:self._order.remove(arrow.entity_id)
        except ValueError:pass
        self._scene_version+=1;self._watch();self._wake.set()
    async def remove(self,arrow):
        if not self.contains(arrow):return False
        self._retire(arrow);await self.refresh(instance=arrow.instance);return True
    def _spawn_packet(self,arrow,exact,velocity):
        owner=self.owner(arrow);yaw,pitch=arrow.rotation
        etype = 123 if arrow.stack.item_id == self._spectral_item else self._data['entity_type']
        return SpawnEntity(arrow.entity_id,arrow.uuid,etype,*exact,angle_byte(yaw),angle_byte(pitch),
                           velocity,owner.entity_id if owner is not None else 0)
    def _absolute_packet(self,arrow,exact,velocity,on_ground):
        return EntityPositionSync(arrow.entity_id,*exact,*arrow.rotation,on_ground,*velocity)
    def _metadata(self,arrow,payload):
        keys,types=self._data['metadata_keys'],self._data['metadata_types']
        entries=((keys['flags'],types['flags'],payload[0]),(keys['in_ground'],types['boolean'],payload[1]))
        if payload[2] is not None:entries=((keys['shared_flags'],types['flags'],payload[2]),)+entries
        if len(payload)==4:entries+=((11,1,payload[3]),)  # tools/CheckPotionCloud.java
        return EntityMetadata(arrow.entity_id,entries)
    async def _special_hit(self,arrow,target,living):
        policy=getattr(self.vitals,'_effect_service',None)
        if not living and not self.vitals.can_act(target):return
        if arrow.stack.item_id==self._spectral_item:
            if living or policy is None or not policy._active:return
            effects=()
            additions=(('glowing',0,200,6),)
        else:
            pot=arrow.stack._component(POTION_CONTENTS)
            if pot is None:return
            effects=potion_effects(pot)
            if not effects:return
            additions=((eid,amp,max(1,dur//8) if dur>0 else dur,flags)
                       for eid,amp,dur,flags in effects)
        if not living and policy is not None and policy._active:
            # One guarded transaction for mixtures, preserving flags and infinite durations.
            try:batch=await policy.prepare(target,additions)
            except MemoryError:return
            if batch is not None:
                try:
                    if self._active and target.instance is arrow.instance and batch.valid():
                        batch.commit()
                        await batch.publish()
                finally:batch.abort()
            return
        provider=self.entities if living else self.vitals
        for eid,amp,dur,_ in effects:
            if eid not in (5,6) or not dur:continue
            if not self._active or target.instance is not arrow.instance:return
            if living and (target.dead or not provider.contains(target)):return
            heal=(eid==5)!=(living and target.kind.name in INVERTED_HEALING)
            if heal:
                await provider.heal(target,float(4<<min(amp,10)))
            else:
                await provider.damage(target,float(6<<min(amp,10)),damage_type='minecraft:indirect_magic',
                                      attacker=self.owner(arrow))

    def _box(self,actor):
        if isinstance(actor,LivingEntity):width,height=f32(actor.width),f32(actor.height)
        else:
            motion=getattr(self.server,'_player_motion',None);state=motion._states.get(actor) if motion is not None else None
            pose=state.pose if state is not None else 'standing'
            width,height=(f32(v) for v in (motion.data['poses'][pose] if motion is not None else (.6,1.8)))
        x,y,z=actor.position;r=width/2
        return x-r,y,z-r,x+r,y+height,z+r
    def _candidates(self,arrow,start,end):
        r=1.25+self._actor_radius
        for cx in range(math.floor(min(start[0],end[0])-r)//16,math.floor(max(start[0],end[0])+r)//16+1):
            for cz in range(math.floor(min(start[2],end[2])-r)//16,math.floor(max(start[2],end[2])+r)//16+1):
                key=(arrow.instance,cx,cz)
                for identity in self._player_cells.get(key,()):
                    player=self._players[identity][0]
                    if self._live(player) and self.vitals.can_act(player) and player.game_mode!=3:yield player
                if self.entities is not None:
                    for identity in self.entities._cells.get(key,()):
                        entity=self.entities.get(identity)
                        if entity is not None and not entity.dead and self.entities.contains(entity):yield entity
    def _active_chunk(self,instance,cx,cz):return any(self._live(p) and p.has_chunk(cx,cz) for p in instance.players)
    def _water(self,ctx,point):
        x,y,z=point;lo=(x-.249,y+.001,z-.249);hi=(x+.249,y+.499,z+.249)
        for by in range(math.floor(lo[1]),math.ceil(hi[1])):
            for bz in range(math.floor(lo[2]),math.ceil(hi[2])):
                for bx in range(math.floor(lo[0]),math.ceil(hi[0])):
                    state=ctx.read((bx,by,bz))
                    if not self.basic.fluid(state):continue
                    block=self.collision.rules.data.block(state)
                    if block.name=='lava':continue
                    above=ctx.read((bx,by+1,bz))
                    full=self.basic.fluid(above) and self.collision.rules.data.block(above).name!='lava'
                    level=int(block.properties(state).get('level','0')) if block.name=='water' else 0
                    height=1. if full else f32((8-(level&7) if level<8 else 8)/9)
                    if by+height>=lo[1]:return True
        return False
    def _position(self,arrow,point,velocity):
        arrow.x,arrow.y,arrow.z=point;arrow.vx,arrow.vy,arrow.vz=velocity
        arrow.revision+=1;self._index(arrow);self._scene_version+=1
    async def _sound(self,instance,point,pitch,name='minecraft:entity.arrow.hit',category=6):
        packet=NamedSound(name,category,point,1.,pitch)
        players=[p for p in instance.players if self._live(p) and sum((a-b)**2 for a,b in zip(p.position,point))<16**2]
        for start in range(0,len(players),16):await asyncio.gather(*(self._send(p,packet) for p in players[start:start+16]))
    def _hit_pitch(self):return f32(f32(1.2)/f32(f32(self.rng.randrange(1<<24)/(1<<24)*f32(.2))+f32(.9)))
    async def _impact(self,arrow,target,point,velocity,ctx,burning):
        before=arrow.position,arrow.velocity;target_position=target.position;box=self._box(target)
        living=isinstance(target,LivingEntity);provider=self.entities if living else self.vitals
        if living and (bosses:=getattr(self.server,'_bosses',None)) is not None and bosses._active and bosses.arrow_immune(target):
            reflected=tuple(v*-.2 for v in velocity)
            self._position(arrow,point,reflected)
            return False
        if living and (abilities:=getattr(self.server,'_mob_abilities',None)) is not None and abilities._active and await abilities.arrow_evaded(target,arrow):
            self._retire(arrow)
            await self.refresh(instance=arrow.instance)
            return False
        motion=target._owner._motion if living else None
        source=self.owner(arrow) or arrow;committed=False;successful=False;fresh=False
        scaling=self.vitals.difficulty if not living and isinstance(source,LivingEntity) else None
        fire=self.fire_service() if burning else None
        plan=None
        if fire is not None and (not living or target.kind.name!='enderman'):
            try:plan=fire.prepare(target,self._data['target_fire_seconds'],before_armor_wear=True)
            except MemoryError:return None
        def guard():
            nonlocal fresh
            valid=(self.contains(arrow) and target.instance is arrow.instance and target.position==target_position
                   and self._box(target)==box and ctx.valid() and arrow.position==point and arrow.velocity==velocity
                   and (self.owner(arrow) or arrow) is source and (not burning or fire is self.fire_service())
                   and (scaling is None or self.vitals.difficulty==scaling)
                   and (plan is None or plan.valid()))
            if living:
                valid=valid and self.entities.contains(target) and not target.dead and target._owner._motion is motion
                fresh=self.entities.clock()>=target._immune_until
            return valid
        def commit():
            nonlocal committed,successful
            self._retire(arrow);committed=successful=True
            if not living and plan is not None:plan.commit()
            if motion is not None and not target.dead and motion.tracked(target):
                if fresh:motion.knockback(target,(velocity[0],velocity[2]),strength=self._data.get('hit_strength',.4000000059604645))
                horizontal=math.hypot(velocity[0],velocity[2])
                if arrow.punch and horizontal>=1e-4:
                    motion.push(target,(velocity[0]/horizontal*.6*arrow.punch,.1,velocity[2]/horizontal*.6*arrow.punch))
        try:
            arrow.x,arrow.y,arrow.z=point;arrow.vx,arrow.vy,arrow.vz=velocity;arrow.busy=True
            damage=arrow_damage(velocity,arrow.base_damage,arrow.critical,self.rng)
            if scaling is not None:
                damage=scaled_mob_damage(damage,scaling)
            options={'before_health_change':plan.commit} if living and plan is not None else {}
            result=await provider.damage(target,damage,damage_type='minecraft:arrow',attacker=source,direct=arrow,guard=guard,on_commit=commit,**options)
            if result:
                if arrow.stack.item_id!=self._data['arrow_item'] and target.instance is arrow.instance:
                    await self._special_hit(arrow,target,living)
                return True
            if not self.contains(arrow):return False
            if not guard():
                arrow.x,arrow.y,arrow.z=before[0];arrow.vx,arrow.vy,arrow.vz=before[1];return None
            # Native REVERSE uses -.5, then the arrow rejection path scales .2.
            reflected=tuple(v*-.5*.2 for v in velocity)
            yaw=f32(170+f32(self.rng.randrange(1<<24)/(1<<24)*20));arrow.rotation=(f32(arrow.rotation[0]+yaw),arrow.rotation[1])
            self._position(arrow,point,reflected)
            if sum(v*v for v in reflected)<1e-7:
                items=getattr(self.inventory,'_item_service',None)
                if arrow.pickup=='allowed' and items is not None and items._active:
                    try:lease=items.reserve(arrow.instance,((arrow.stack,point,ZERO),))
                    except (MemoryError,ValueError):lease=None
                    if lease is not None:
                        try:
                            lease.commit();self._retire(arrow);committed=True
                            await lease.publish()
                        finally:lease.abort()
                if not committed:self._retire(arrow);committed=True
            return False
        except BaseException:
            if not committed and self.contains(arrow):
                self._position(arrow,before[0],before[1])
            raise
        finally:
            if plan is not None:plan.abort()
            arrow.busy=False
            if committed:
                try:
                    if plan is not None and fire.is_burning(target):await plan.publish()
                finally:
                    try:await self.refresh(instance=arrow.instance)
                    finally:
                        if successful:await self._sound(arrow.instance,point,self._hit_pitch())

    def _fire_on_path(self,arrow,ctx,start,end):
        if not arrow.burning:return arrow.payload[2]
        fire=self.fire_service()
        return 0 if fire is None or arrow.water or crosses_water(ctx,start,end,fire.fluids) else 1

    def _light_block(self,arrow,pos,state):
        block=self.collision.rules.data.block(state)
        if block.name not in self.fire_service().data['projectile_lightable']:return None
        props=block.properties(state)
        if props['lit'] or props.get('waterlogged'):return None
        if self.can_light is not None and not self.can_light(arrow,pos):return None
        if not self.contains(arrow) or arrow.instance.get_block(*pos)!=state:return None
        lit=block.state(state,lit=True)
        return lit if arrow.instance.set_block(*pos,lit) else None

    async def _publish_light(self,world,pos,old,lit):
        from .block_interaction import broadcast_changes
        try:
            if self.server.events.has(BlocksChangedEvent):
                await self.server.events.emit(BlocksChangedEvent(world,((pos,old,lit),)))
        finally:await broadcast_changes(world,{pos:world.get_block(*pos)},previous={pos:old})
    async def _step(self,arrow):
        ctx=ArrowContext(arrow.instance);start=arrow.position;original=arrow.velocity
        left_owner=arrow.left_owner;arrow.age+=1
        if arrow.y<arrow.instance.encoder.min_y-64:self._retire(arrow);return True
        has_chunk=lambda cx,cz:self._active_chunk(arrow.instance,cx,cz)
        own_state=ctx.read(tuple(math.floor(v) for v in start))
        if own_state:
            pos=tuple(math.floor(v) for v in start)
            if any(all(pos[i]+box[i]<=start[i]<pos[i]+box[i+3] for i in range(3)) for box in self.collision.rules.data.boxes(own_state)):
                arrow.in_ground=True;arrow.ready_at=self.clock();arrow.expires_at=self.clock()+60;arrow.ready_checked=False
                arrow._appearance(self._fire_on_path(arrow,ctx,start,start));self._position(arrow,start,ZERO);return True
        velocity=tuple(v*self._data['water_inertia'] for v in original) if arrow.water else original
        owner=self.owner(arrow)
        if not arrow.left_owner:
            if owner is None:arrow.left_owner=True
            else:
                body=self._box(owner)
                expanded=(min(start[0]-.25,start[0]+velocity[0]-.25)-1,min(start[1],start[1]+velocity[1])-1,
                          min(start[2]-.25,start[2]+velocity[2]-.25)-1,max(start[0]+.25,start[0]+velocity[0]+.25)+1,
                          max(start[1]+.5,start[1]+velocity[1]+.5)+1,max(start[2]+.25,start[2]+velocity[2]+.25)+1)
                arrow.left_owner=not all(body[i]<expanded[i+3] and body[i+3]>expanded[i] for i in range(3))
        end=tuple(a+b for a,b in zip(start,original));block=self.collision.block(ctx,start,end,has_chunk)
        limit=block[0] if block is not None else end;nearest=None;margin=collision_margin(arrow.age-1)
        for target in self._candidates(arrow,start,limit):
            if target.entity_id==arrow.owner_id and not arrow.left_owner:continue
            point=self.collision.actor(ctx,start,limit,self._box(target),margin,has_chunk)
            if point is not None:
                key=(sum((a-b)**2 for a,b in zip(point,start)),target.entity_id)
                if nearest is None or key<nearest[0]:nearest=(key,target,point)
        dirty=False
        contact=nearest[2] if nearest is not None else limit
        if (bosses:=getattr(self.server,'_bosses',None)) is not None and bosses._active:
            crystal=bosses.crystal_on_path(arrow.instance,start,contact)
            if crystal is not None:
                self._retire(arrow)
                await bosses.destroy_crystal(crystal,attacker=owner)
                return True
        fire=self._fire_on_path(arrow,ctx,start,contact)
        # Expiry is after the hit in Projectile.tick. Embedded ticks do not
        # advance age, including after a block edit frees the arrow again.
        after_fire=0 if fire and arrow.age>=self._data['flame_ticks'] else fire
        if nearest is not None:
            try:result=await self._impact(arrow,nearest[1],nearest[2],velocity,ctx,fire==1)
            except BaseException:
                if self.contains(arrow) and arrow.position==start:arrow.age-=1;arrow.left_owner=left_owner
                raise
            dirty=True
            if not self.contains(arrow):return True
            if result is None:
                arrow.age-=1;arrow.left_owner=left_owner;return False
            point=arrow.position;velocity=arrow.velocity
        elif block is not None:
            pos=block[1];old=ctx.read(pos);lit=None
            tnt=getattr(self.server,'_tnt',None)
            ignite_tnt=(fire and tnt is not None and old in tnt.states
                        and (self.can_light is None or self.can_light(arrow,pos))
                        and (not isinstance(owner,LivingEntity) or world_game_rule(arrow.instance,'mob_griefing',True)))
            if fire and self.fire_service() is not None:
                try:lit=self._light_block(arrow,pos,old)
                except MemoryError:
                    arrow.age-=1;arrow.left_owner=left_owner;return False
            point=tuple(v-(0. if d==0 else math.copysign(self._data['impact_offset'],d)) for v,d in zip(block[0],velocity))
            arrow.in_ground=True;arrow.critical=False;arrow._appearance(after_fire)
            arrow.ready_at=self.clock()+.35;arrow.expires_at=self.clock()+60;arrow.ready_checked=False
            self._position(arrow,point,ZERO)
            try:
                if lit is not None:await self._publish_light(arrow.instance,pos,old,lit)
                mech=getattr(self.server,'_mechanisms',None)
                if mech is not None and mech._active and self.collision.rules.data.block(old).name=='target':
                    await mech.hit_target(arrow.instance,pos,block[0],is_arrow=True)
                if ignite_tnt and self.contains(arrow) and arrow.instance.get_block(*pos)==old:
                    try:
                        await tnt.prime(arrow.instance,pos,source=owner)
                    except MemoryError:
                        tnt.capacity_hits += 1
            finally:await self._sound(arrow.instance,point,self._hit_pitch())
            return True
        else:point=end
        if after_fire!=arrow.payload[2]:arrow._appearance(after_fire);dirty=True
        if not arrow.water:velocity=tuple(v*self._data['air_inertia'] for v in velocity)
        velocity=(velocity[0],velocity[1]-.05,velocity[2]);arrow.rotation=arrow_rotation(velocity)
        old_chunk=(math.floor(start[0])//16,math.floor(start[2])//16)
        self._position(arrow,point,velocity);arrow.water=self._water(ctx,point)
        return dirty or arrow.age%20==0 or old_chunk!=(math.floor(point[0])//16,math.floor(point[2])//16)
    async def pickup(self,player,arrow):
        if (not self.contains(arrow) or arrow.busy or arrow.picking or not arrow.in_ground or self.clock()<arrow.ready_at
            or arrow.pickup=='disallowed' or not self._live(player) or not player.can_interact or player.game_mode==3):return False
        viewer=self._viewers.get(player);inv=self.inventory.inventories.get(player)
        if inv is None or viewer is None or arrow.entity_id not in viewer.seen or not self._pickup_near(player,arrow):return False
        if arrow.pickup=='creative_only' and player.game_mode!=1:return False
        before=snapshot(inv);plan=copy_inventory(inv);revision=arrow.revision;arrow.picking=True
        try:
            if arrow.pickup=='allowed' and plan._merge(arrow.stack,self.inventory.pickup_targets(inv,arrow.stack),self.inventory.data) is not None:return False
            if self.server.events.has(ItemPickupEvent):
                event=await self.server.events.emit(ItemPickupEvent(player,arrow,1))
                if event.cancelled:return False
                if event.count!=1:raise ValueError('ordinary arrow pickup count must remain one')
            if (not self.contains(arrow) or arrow.revision!=revision or not arrow.in_ground or not self._pickup_near(player,arrow) or not player.can_interact or player.game_mode==3
                or self.inventory.inventories.get(player) is not inv or snapshot(inv)!=before):return False
            if arrow.pickup=='creative_only' and player.game_mode!=1:return False
            if arrow.pickup=='allowed':inv.slots[:]=plan.slots;inv.bump()
            arrow.serial+=1;arrow.taken_by=player.entity_id;arrow.taken_count=1;self._retire(arrow)
            try:await self.refresh(instance=arrow.instance)
            finally:
                if not player.connection.closing:await self.inventory.refresh_inventory(player)
            return True
        finally:arrow.picking=False
    def _pickup_near(self,player,arrow):
        if player.instance is not arrow.instance or not player.has_chunk(math.floor(arrow.x)//16,math.floor(arrow.z)//16):return False
        box=self._box(player);point=arrow.position
        return all(point[i]-(.25 if i!=1 else 0.)<box[i+3]+(1 if i!=1 else .5)
                   and point[i]+(.25 if i!=1 else .5)>box[i]-(1 if i!=1 else .5) for i in range(3))
    async def _pickup_player(self,player):
        if not self._live(player):return
        # Spatial item cells cover only the local native touch box.
        x,y,z=player.position;seen=set()
        for cx in range(math.floor(x-2)//4,math.floor(x+2)//4+1):
            for cy in range(math.floor(y-1)//4,math.floor(y+3)//4+1):
                for cz in range(math.floor(z-2)//4,math.floor(z+2)//4+1):
                    seen.update(self._cells.get((player.instance,cx,cy,cz),()))
        for identity in sorted(seen):
            arrow=self._items.get(identity)
            if arrow is not None:await self.pickup(player,arrow)
    def _deadline(self):
        deadline=math.inf;chunks={}
        for arrow in self._items.values():
            if arrow.in_ground:
                deadline=min(deadline,arrow.expires_at,arrow.ready_at if not arrow.ready_checked else math.inf,
                             self.clock() if arrow.ground_dirty else math.inf)
            else:
                key=(arrow.instance,math.floor(arrow.x)//16,math.floor(arrow.z)//16)
                if key not in chunks:chunks[key]=self._active_chunk(*key)
                if chunks[key]:deadline=min(deadline,arrow.last_step+.05)
        return deadline
    async def tick(self):
        if not self._active or self._ticking:return 0
        self._ticking=True;now=self.clock();started=time.perf_counter();steps=0;worlds=set()
        try:
            for _ in range(len(self._order)):
                identity=self._order.popleft();arrow=self._items.get(identity)
                if arrow is None:continue
                try:
                    if arrow.in_ground:
                        if arrow.ground_dirty or not self.auto_tick:
                            arrow.ground_dirty=False
                            ctx=ArrowContext(arrow.instance)
                            if arrow.burning and not self._fire_on_path(arrow,ctx,arrow.position,arrow.position):
                                arrow._appearance(0);self._scene_version+=1;worlds.add(arrow.instance)
                            if not self.collision.embedded(ctx,arrow.position):
                                arrow.in_ground=False;arrow.expires_at=math.inf;arrow._appearance(arrow.payload[2])
                                arrow.last_step=now-.05;self._scene_version+=1;worlds.add(arrow.instance)
                        if arrow.in_ground and now>=arrow.expires_at:self._retire(arrow);worlds.add(arrow.instance)
                        elif arrow.in_ground and not arrow.ready_checked and now>=arrow.ready_at:
                            arrow.ready_checked=True
                            for player,_ in tuple(self._players.values()):await self.pickup(player,arrow)
                    if self.contains(arrow) and not arrow.in_ground and now+1e-8>=arrow.last_step+.05:
                        if self._active_chunk(arrow.instance,math.floor(arrow.x)//16,math.floor(arrow.z)//16):
                            arrow.last_step=now;steps+=1
                            revision=arrow.revision
                            try:
                                if await self._step(arrow):worlds.add(arrow.instance)
                            except BaseException:
                                if arrow.revision!=revision:worlds.add(arrow.instance)
                                raise
                finally:
                    if self.contains(arrow):self._order.append(identity)
                if steps>=self.max_steps or time.perf_counter()-started>=self.work_seconds:break
            return steps
        finally:
            try:
                for world in worlds:await self.refresh(instance=world)
            finally:self._ticking=False
    def _ensure_worker(self):
        if self._active and self.auto_tick and self._items and self._worker is None and self.worker_error is None and math.isfinite(self._deadline()):
            self._worker=asyncio.create_task(self._run(),name='arrow-physics')
    async def _run(self):
        try:
            while self._active and self.auto_tick and self._items:
                self._wake.clear();await self.tick();deadline=self._deadline()
                if not math.isfinite(deadline):break
                delay=max(0.,deadline-self.clock())
                if not delay:await asyncio.sleep(0);continue
                self._timer=asyncio.get_running_loop().call_later(delay,self._wake.set)
                try:await self._wake.wait()
                finally:self._timer.cancel();self._timer=None
        except asyncio.CancelledError:
            if self._active:self.worker_error='CancelledError: arrow worker cancelled; use resume()'
            raise
        except Exception as error:
            self.worker_error=f'{type(error).__name__}: {error}'
            from ..log import get_logger
            get_logger('arrows').exception('Arrow worker stopped; use resume() after repair')
        finally:self._worker=None
    def resume(self):self.worker_error=None;self._ensure_worker()
    async def on_view(self,event):
        if not self._track_player(event.player):await event.player.disconnect('Arrow player capacity reached');return
        await self._refresh_viewer(event.player);await self._pickup_player(event.player);self._wake.set();self._ensure_worker()
    async def on_position(self,event):
        self._track_player(event.player);viewer=self._viewers.get(event.player)
        if viewer is None or len(viewer.seen)>=self.max_visible:await self._refresh_viewer(event.player)
        await self._pickup_player(event.player)
    async def on_inventory(self,event):await self._pickup_player(event.player)
    async def on_leave(self,event):
        self._forget_player(event.player.entity_id);viewer=self._viewers.pop(event.player,None)
        if viewer is not None:viewer.seen.clear()
        self._wake.set()
    async def on_world_reset(self,event):
        await self.on_leave(event)
    def on_blocks(self,event):
        for arrow in self._items.values():
            if arrow.instance is event.instance and arrow.in_ground:
                if any(all(abs(arrow.position[i]-pos[i])<2 for i in range(3)) for pos,_,_ in event.changes):arrow.ground_dirty=True
        self._wake.set();self._ensure_worker()
    async def close(self):
        if self._detach_fire is not None:self._detach_fire();self._detach_fire=None
        self._active=False;self._epoch+=1;self._reserved=0;self._wake.set();self._unwatch()
        writer=_WRITER.get();reentrant=writer is not None and writer[0] is self
        if reentrant:
            self._viewers.pop(writer[1],None);await writer[1].connection.close()
        worker=self._worker
        if worker is not None and worker is not asyncio.current_task() and not reentrant:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
        for arrow in tuple(self._items.values()):self._retire(arrow)
        await self.refresh();self._viewers.clear();self._order.clear();self._cells.clear()
        if self._timer is not None:self._timer.cancel();self._timer=None
