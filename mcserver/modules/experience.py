"""Optional bounded XP orbs, collection and native player XP arithmetic."""
import asyncio
from contextvars import ContextVar
import json
import math
from pathlib import Path
import random
import time
import uuid

from ..events import (ExperienceAwardEvent,ExperiencePickupEvent,PlayerJoinEvent,PlayerLeaveEvent,
    PlayerPositionEvent,PlayerViewEvent,PlayerWorldResetEvent,BlocksChangedEvent)
from ..protocol.packets.entities import EntityMetadata
from ..world.experience import gain,gain_steps,split
from .entity_replication import EntityReplication,_WRITER
from .vitals import _XP_WRITER

_RUNNING=ContextVar('experience_callback_owner',default=None)


class ExperienceOrb:
    __slots__=('entity_id','uuid','instance','_value','count','x','y','z','vx','vy','vz','alive','on_ground',
        'expires_at','resting','last_physics','moving_slot','key','serial','taken_by','taken_count',
        'picking','following','merge_pending','merge_at','retry_at')
    def __init__(self,identity,instance,value,position,velocity,now,lifetime,physics):
        self.entity_id=identity;self.uuid=uuid.uuid4();self.instance=instance;self._value=value;self.count=1
        self.x,self.y,self.z=position;self.vx,self.vy,self.vz=velocity;self.alive=False;self.on_ground=False
        self.expires_at=now+lifetime;self.resting=not physics;self.last_physics=now;self.moving_slot=-1;self.key=None
        self.serial=0;self.taken_by=None;self.taken_count=0;self.picking=False;self.following=None
        self.merge_pending=True;self.merge_at=now+.05;self.retry_at=now
    @property
    def value(self):return self._value
    @property
    def payload(self):return self._value
    @property
    def position(self):return self.x,self.y,self.z
    @property
    def velocity(self):return self.vx,self.vy,self.vz


class ExperienceBatch:
    """Prepare capacity and identities; commit synchronously, then publish."""
    __slots__=('module','instance','entities','additions','epoch','done','committed','lifetime')
    def __init__(self,module,instance,entities,additions,lifetime=None):
        self.module,self.instance,self.entities,self.additions=module,instance,tuple(entities),tuple(additions)
        self.epoch=module._epoch;self.done=self.committed=False
        self.lifetime=lifetime
    def valid(self):
        m=self.module
        return (not self.done and m._active and not m._context._closed and m._epoch==self.epoch and
            m.server.instances.get(self.instance.name) is self.instance and
            all(orb.alive and not orb.picking and orb.count==count and orb.serial==serial
                for orb,count,serial,add in self.additions))
    def abort(self):
        if self.done:return
        self.done=True;m=self.module
        if m._epoch==self.epoch:
            m._reserved-=len(self.entities);m._prepared.discard(self)
            for orb,count,serial,add in self.additions:m._merge_reserved.discard(orb)
            if not m._prepared:m._prepared.clear()
            if not m._merge_reserved:m._merge_reserved.clear()
    def commit(self):
        if not self.valid():raise RuntimeError('XP reservation is no longer current')
        m=self.module
        if m.auto_tick:asyncio.get_running_loop()
        now=m.clock();lifetime=m.lifetime if self.lifetime is None else self.lifetime
        for orb,count,serial,add in self.additions:
            orb.count+=add;orb.serial+=1
            orb.expires_at=now+lifetime if self.lifetime is None else max(orb.expires_at,now+lifetime)
            orb.merge_pending=True;orb.merge_at=now+.05
            m._merge_reserved.discard(orb)
        for orb in self.entities:
            orb.alive=True;orb.expires_at=now+lifetime;orb.last_physics=now;orb.retry_at=now
            m._items[orb.entity_id]=orb;m._index(orb);m._activate(orb)
        m._reserved-=len(self.entities);m._prepared.discard(self);self.done=self.committed=True
        if not m._prepared:m._prepared.clear()
        if not m._merge_reserved:m._merge_reserved.clear()
        if self.entities or self.additions:m._scene_version+=1;m._dirty=True;m._watch();m._schedule()
        return self.entities
    async def publish(self):
        if self.committed:await self.module._publish()
    def __enter__(self):return self
    def __exit__(self,*args):self.abort()


class ExperienceModule(EntityReplication):
    def __init__(self,vitals,*,max_orbs=1024,max_visible=256,max_players=1024,max_prepared=64,
        physics=True,auto_tick=True,lifetime=300.,physics_budget=128,work_ms=4.,write_timeout=.25,
        clock=time.monotonic,rng=None):
        for name,value,low,high in (('max_orbs',max_orbs,0,4096),('max_visible',max_visible,1,4096),
            ('max_players',max_players,1,16384),('max_prepared',max_prepared,1,128),('physics_budget',physics_budget,1,4096)):
            if type(value) is not int or not low<=value<=high:raise ValueError('invalid '+name)
        if not all(math.isfinite(value) and value>0 for value in (lifetime,work_ms,write_timeout)):raise ValueError('invalid XP timings')
        self.vitals=vitals;self.max_items=max_orbs;self.max_visible=max_visible;self.max_players=max_players;self.max_prepared=max_prepared
        self.physics=bool(physics);self.auto_tick=bool(auto_tick);self.lifetime=lifetime;self.physics_budget=physics_budget
        self.work_ms,self.write_timeout,self.clock=work_ms,write_timeout,clock;self.rng=random.Random() if rng is None else rng
        self._items={};self._cells={};self._viewers={};self._moving=[];self._cursor=0;self._maintenance_cursor=0;self._watchers=[]
        self._prepared=set();self._merge_reserved=set();self._reserved=0;self._pending_xp=set();self._cooldowns={};self._collecting=set()
        self._active=False;self._epoch=0;self._context=None;self.server=None;self._data=None;self._physics=None;self._mending_id=-1
        self._scene_version=0;self._dirty=False;self._worker=None;self._timer=None;self._wake=asyncio.Event();self.worker_error=None

    def setup(self,context):
        parent=self.vitals._context
        if parent is None or parent._closed or parent.server is not context.server:raise ValueError('install vitals first')
        if getattr(self.vitals,'_experience_service',None) is not None:raise ValueError('vitals already has an XP service')
        self._context=context;self.server=context.server;self._active=True;self._epoch+=1
        self.vitals._experience_service=self;context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        raw=json.loads((Path(__file__).parents[1]/'data/experience.json').read_text(encoding='utf-8'))
        self._data={key:raw[key] for key in ('entity_type','value_key','value_type','no_gravity_key','boolean_type')}
        try:self._mending_id=context.server.registries.index_of('minecraft:enchantment','minecraft:mending')
        except KeyError:self._mending_id=-1
        if self.physics:
            from ..world.experience_physics import ExperiencePhysics
            self._physics=ExperiencePhysics()
        context.on(PlayerLeaveEvent,self.on_leave);context.on(PlayerWorldResetEvent,self.on_reset)

    def _clear(self):
        if getattr(self.vitals,'_experience_service',None) is self:del self.vitals._experience_service
        self._active=False;self._unwatch();self.server=None
    @property
    def orbs(self):return tuple(self._items.values())
    @property
    def reserved_count(self):return self._reserved
    def _live(self,player):return player.connection.play_joined and not player.connection.closing and self.vitals.get(player) is not None
    def _metadata(self,orb,value):
        d=self._data
        return EntityMetadata(orb.entity_id,((d['value_key'],d['value_type'],value),
            (d['no_gravity_key'],d['boolean_type'],not self.physics)))

    def _watch(self):
        if self._active and self._items and not self._watchers:
            for kind,callback in ((PlayerJoinEvent,self.on_view),(PlayerViewEvent,self.on_view),
                (PlayerPositionEvent,self.on_position),(BlocksChangedEvent,self.on_blocks)):
                self._watchers.append(self.server.events.on(kind,callback))
        elif not self._items:self._unwatch()
    def _unwatch(self):
        for remove in self._watchers:remove()
        self._watchers.clear()
    def _gateway_eligible(self,orb):
        return (self._active and orb.alive and not orb.picking and self.clock()<orb.expires_at
                and self._items.get(orb.entity_id) is orb)

    @staticmethod
    def _gateway_size(orb):
        return .5,.5

    def _gateway_move(self,orb,point):
        orb.x,orb.y,orb.z=point
        orb.on_ground=False;orb.resting=not self.physics;orb.following=None
        orb.last_physics=orb.retry_at=self.clock()
        orb.merge_pending=True;orb.merge_at=orb.retry_at+.05
        self._index(orb);self._activate(orb)
        self._scene_version+=1;self._dirty=True;self._schedule()
        for viewer in self._viewers.values():
            seen=viewer.seen.get(orb.entity_id)
            if seen is not None:seen.force_sync=True

    def _index(self,orb):
        key=(orb.instance,math.floor(orb.x)//4,math.floor(orb.y)//4,math.floor(orb.z)//4)
        if key!=orb.key:
            self._unindex(orb);self._cells.setdefault(key,set()).add(orb.entity_id);orb.key=key
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:
            return gateways.notice(self,orb,orb.x,orb.y,orb.z,.5,.5)
    def _unindex(self,orb):
        if orb.key is not None:
            ids=self._cells.get(orb.key)
            if ids is not None:
                ids.discard(orb.entity_id)
                if not ids:self._cells.pop(orb.key,None)
                if not self._cells:self._cells.clear()
            orb.key=None
    def _near(self,instance,x,y,z,radius=1):
        cx,cy,cz=math.floor(x)//4,math.floor(y)//4,math.floor(z)//4
        for bx in range(cx-radius,cx+radius+1):
            for by in range(cy-radius,cy+radius+1):
                for bz in range(cz-radius,cz+radius+1):
                    for identity in tuple(self._cells.get((instance,bx,by,bz),())):
                        orb=self._items.get(identity)
                        if orb is not None:yield orb
    def _activate(self,orb):
        if self.physics and orb.alive and not orb.resting and orb.moving_slot<0:
            orb.moving_slot=len(self._moving);self._moving.append(orb.entity_id)
    def _deactivate(self,orb):
        if orb.moving_slot<0:return
        slot=orb.moving_slot;last=self._moving.pop();orb.moving_slot=-1
        if slot<len(self._moving):self._moving[slot]=last;self._items[last].moving_slot=slot
        if not self._moving:self._cursor=0
    def _retire(self,orb):
        if not orb.alive:return
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:gateways.forget(orb)
        self._deactivate(orb);orb.alive=False;self._items.pop(orb.entity_id,None);self._unindex(orb)
        if not self._items:self._items.clear()
        self._scene_version+=1;self._dirty=True;self._watch();self._schedule()

    def reserve(self,instance,points,position,*,velocity=None,lifetime=None,allow_outside_height=False,exact_values=False):
        if not self._active or self._context._closed:raise RuntimeError('XP module is not installed')
        if self.server.instances.get(instance.name) is not instance:raise ValueError('foreign XP instance')
        if len(position)!=3 or not all(math.isfinite(v) for v in position):raise ValueError('invalid XP position')
        x,y,z=position;e=instance.encoder
        height_ok=abs(y)<30000000 if allow_outside_height else e.min_y-64<=y<e.min_y+e.height+64
        if abs(x)>=30000000 or abs(z)>=30000000 or not height_ok:raise ValueError('XP position outside bounds')
        if lifetime is not None and (not math.isfinite(lifetime) or lifetime<=0):raise ValueError('positive XP lifetime required')
        if velocity is not None and (len(velocity)!=3 or not all(math.isfinite(v) and abs(v)<=2 for v in velocity)):raise ValueError('invalid XP velocity')
        if len(self._prepared)>=self.max_prepared:raise MemoryError('XP preparation limit reached')
        awards=(points,) if type(points) is int else points
        if not isinstance(awards,(tuple,list)) or len(awards)>128:raise ValueError('invalid XP awards')
        values=[]
        for amount in awards:
            if exact_values:
                if type(amount) is not int or not 1<=amount<=2147483647:raise ValueError('positive exact orb value required')
                values.append(amount)
            else:values.extend(split(amount,limit=128-len(values)))
        now=self.clock();entities=[];additions={};groups={}
        # Native award chooses one of40 ID groups for each value. Index the
        # nearby candidates once, instead of rescanning up to1024 entities for
        # every fragment in a prepared transaction.
        for orb in self._near(instance,x,y,z):
            if (orb not in self._merge_reserved and not orb.picking and abs(orb.x-x)<.75 and
                abs(orb.z-z)<.75 and orb.y<y+.5 and orb.y+.5>y-.5):
                groups.setdefault((orb.value,orb.entity_id%40),orb)
        for value in values:
            group=self.rng.randrange(40)
            match=groups.get((value,group))
            if match is not None:
                if not match.alive:match.count+=1
                else:
                    old=additions.get(match,(match.count,match.serial,0));additions[match]=(old[0],old[1],old[2]+1)
                if match.count+additions.get(match,(0,0,0))[2]>0x7fffffff:raise MemoryError('XP orb count limit reached')
                continue
            if len(self._items)+self._reserved+len(entities)+1>self.max_items:raise MemoryError('XP orb limit reached')
            identity=self.server.next_entity_id()
            if not 0<identity<=0x7fffffff:raise OverflowError('XP entity ID outside protocol range')
            speed=tuple(velocity) if velocity is not None else ((self.rng.random()*.2-.1)*2,self.rng.random()*.4,(self.rng.random()*.2-.1)*2)
            orb=ExperienceOrb(identity,instance,value,tuple(position),speed,now,self.lifetime,self.physics)
            entities.append(orb);groups.setdefault((value,identity%40),orb)
        batch=ExperienceBatch(self,instance,entities,((orb,*values) for orb,values in additions.items()),lifetime)
        self._reserved+=len(entities);self._prepared.add(batch);self._merge_reserved.update(additions);return batch

    async def prepare(self,instance,points,position,*,velocity=None):
        return await self.prepare_awards(instance,(points,),position,velocity=velocity)

    async def prepare_awards(self,instance,awards,position,*,velocity=None):
        if not isinstance(awards,(tuple,list)) or len(awards)>128:raise ValueError('invalid XP awards')
        epoch=self._epoch
        amounts=[]
        for points in awards:
            if self._active and self.server.events.has(ExperienceAwardEvent):
                event=await self.server.events.emit(ExperienceAwardEvent(instance,tuple(position),points))
                if event.cancelled:return None
                points=event.amount
            amounts.append(points)
            if not self._active or epoch!=self._epoch:return None
        if not self._active or epoch!=self._epoch:return None
        return self.reserve(instance,tuple(amounts),position,velocity=velocity)
    async def award(self,instance,points,position,*,velocity=None):
        batch=await self.prepare(instance,points,position,velocity=velocity)
        if batch is None:return ()
        try:
            entities=batch.commit();await batch.publish();return entities
        finally:batch.abort()
    async def remove(self,orb):
        if self._items.get(orb.entity_id) is not orb:return False
        self._retire(orb);await self._publish();return True

    def _source(self,player):
        state=self.vitals.get(player)
        return (state,state.progress,state.level,state.experience,state.revision,player.instance,player.game_mode) if state is not None else None
    def _actor_room(self,player):
        return (player in self._cooldowns or player in self._pending_xp or
            len(self._cooldowns)+sum(p not in self._cooldowns for p in self._pending_xp)<self.max_players)
    def _commit_gain(self,player,balance):
        state=self.vitals.get(player);state.progress,state.level,state.experience=balance.progress,balance.level,balance.total
        state.revision+=1;self._pending_xp.add(player);self._schedule()
    async def give_points(self,player,points):
        if not self._active or not self.vitals.can_act(player) or not self._actor_room(player):return False
        source=self._source(player);state=source[0];steps=gain_steps(state.progress,state.level,state.experience,points)
        while True:
            try:next(steps)
            except StopIteration as result:balance=result.value;break
            await asyncio.sleep(0)
            if not self._active or not self.vitals.can_act(player) or self._source(player)!=source:return False
        if not self._active or not self.vitals.can_act(player) or self._source(player)!=source:return False
        self._commit_gain(player,balance);await self._publish();return True

    def _touching(self,player,orb):
        if not self._eligible(player,orb) or not self.vitals.can_act(player) or player.game_mode==3:return False
        x,y,z=player.position
        return abs(orb.x-x)<1.55 and abs(orb.z-z)<1.55 and y-1<orb.y<y+2.3
    async def pickup(self,player,orb):
        viewer=self._viewers.get(player);now=self.clock()
        if (orb.picking or not orb.alive or player in self._collecting or now<self._cooldowns.get(player,-math.inf) or
            not self._touching(player,orb) or viewer is None or orb.entity_id not in viewer.seen or
            not viewer.seen[orb.entity_id].spawned or not self._actor_room(player)):return False
        source=self._source(player);before=(orb.value,orb.count,orb.serial);epoch=self._epoch
        orb.picking=True;self._collecting.add(player)
        try:
            amount=orb.value
            if self.server.events.has(ExperiencePickupEvent):
                event=await self.server.events.emit(ExperiencePickupEvent(player,orb,amount))
                if event.cancelled:return False
                amount=event.value
            if (not self._active or epoch!=self._epoch or not self._touching(player,orb) or
                not self._actor_room(player) or self._source(player)!=source or before!=(orb.value,orb.count,orb.serial)):return False
            repaired_inv=None
            if amount>0 and self._mending_id>=0:
                inv_owner=self.server.service('inventory')
                inv=inv_owner.inventories.get(player) if inv_owner is not None else None
                if inv is not None:
                    candidates=[slot for slot in (36+inv.selected,45,5,6,7,8)
                                if (stack:=inv.slots[slot]) is not None and stack.damage>0 and
                                any(eid==self._mending_id and lvl>0 for eid,lvl in stack.enchantments)]
                    if candidates:
                        chosen_slot=self.rng.choice(candidates);stack=inv.slots[chosen_slot]
                        repaired=min(stack.damage,amount*2);used=(repaired+1)//2
                        inv.slots[chosen_slot]=stack.with_damage(stack.damage-repaired)
                        inv.bump();amount=max(0,amount-used);repaired_inv=inv_owner
            balance=gain(source[1],source[2],source[3],amount)
            self._commit_gain(player,balance);self._cooldowns[player]=self.clock()+.1
            orb.count-=1;orb.serial+=1;orb.taken_by=player.entity_id;orb.taken_count=1
            self._scene_version+=1;self._dirty=True
            if not orb.count:self._retire(orb)
            else:orb.retry_at=now+.1
            await self._publish()
            if repaired_inv is not None:await repaired_inv.refresh_inventory(player)
            return True
        finally:
            orb.picking=False;self._collecting.discard(player)
            if not self._collecting:self._collecting.clear()

    async def _pickup_player(self,player):
        now=self.clock()
        if not self._active or not self._live(player) or now<self._cooldowns.get(player,-math.inf):return
        candidates=[orb for orb in self._near(player.instance,*player.position) if self._touching(player,orb)]
        if candidates:
            chosen=self.rng.choice(candidates);chosen.retry_at=now+.05
            await self.pickup(player,chosen)

    def _merge(self,orb):
        orb.merge_pending=False
        if not orb.alive or orb.picking:return
        for other in tuple(self._near(orb.instance,*orb.position)):
            if (other is orb or other.picking or other.value!=orb.value or (other.entity_id-orb.entity_id)%40 or
                abs(other.x-orb.x)>=1 or abs(other.z-orb.z)>=1 or abs(other.y-orb.y)>=1):continue
            if orb.count+other.count>0x7fffffff:continue
            orb.count+=other.count;orb.serial+=1;orb.expires_at=max(orb.expires_at,other.expires_at)
            self._retire(other)

    def _target(self,orb,cache):
        def valid(player):
            return (player is not None and player.instance is orb.instance and player.game_mode!=3 and self.vitals.can_act(player) and
                sum((player.position[i]-orb.position[i])**2 for i in range(3))<=64)
        player=orb.following
        if not valid(player):
            cells=cache.get(orb.instance)
            if cells is None:
                cells={}
                for candidate in tuple(orb.instance.players):
                    if candidate.game_mode!=3 and self.vitals.can_act(candidate):
                        key=tuple(math.floor(v)//8 for v in candidate.position);cells.setdefault(key,[]).append(candidate)
                cache[orb.instance]=cells
            cx,cy,cz=(math.floor(v)//8 for v in orb.position);candidates=[]
            for x in range(cx-1,cx+2):
                for y in range(cy-1,cy+2):
                    for z in range(cz-1,cz+2):candidates.extend(p for p in cells.get((x,y,z),()) if valid(p))
            player=min(candidates,key=lambda p:sum((p.position[i]-orb.position[i])**2 for i in range(3)),default=None)
            orb.following=player
        if player is None:return None
        x,y,z=player.position;return x,y+.81,z

    async def _publish(self):
        version=self._scene_version
        await self.refresh()
        if version==self._scene_version:self._dirty=False
        players=tuple(self._pending_xp)
        async def flush(player):
            await self.vitals._experience(player)
        for start in range(0,len(players),16):await asyncio.gather(*(flush(p) for p in players[start:start+16]))
        if not self._pending_xp:self._pending_xp.clear()
        if not self._viewers:self._viewers.clear()

    async def tick(self):
        if not self._active:return
        token=_RUNNING.set(self)
        try:
            now=self.clock();cache={};targets={};started=time.perf_counter()
            for player,until in tuple(self._cooldowns.items()):
                if now>=until:self._cooldowns.pop(player,None)
            if not self._cooldowns:self._cooldowns.clear()
            for _ in range(min(len(self._moving),self.physics_budget)):
                if not self._moving or (time.perf_counter()-started)*1000>=self.work_ms*.5:break
                self._cursor%=len(self._moving);orb=self._items[self._moving[self._cursor]];self._cursor+=1
                steps=min(4,int((now-orb.last_physics+1e-7)/.05))
                if steps:
                    orb.last_physics=now
                    for _ in range(steps):
                        pos,vel,ground,rest=self._physics.move(orb.instance,orb.position,orb.velocity,cache,self._target(orb,targets))
                        orb.x,orb.y,orb.z=pos;orb.vx,orb.vy,orb.vz=vel;orb.on_ground,orb.resting=ground,rest
                        entered=self._index(orb);orb.retry_at=now
                        if not orb.merge_pending:orb.merge_at=now+1
                        orb.merge_pending=True
                        self._scene_version+=1;self._dirty=True
                        if rest or entered:break
                    if orb.resting:self._deactivate(orb)
            gateways=getattr(self.server,'_gateway_contacts',None)
            if gateways is not None and gateways._pending:
                await gateways.flush(self)
                if not self._active:return
            for orb in tuple(self._items.values()):
                if now>=orb.expires_at or orb.y<orb.instance.encoder.min_y-64:self._retire(orb)
            started=time.perf_counter()
            orbs=tuple(self._items.values())
            for _ in range(min(len(orbs),self.physics_budget)):
                if (time.perf_counter()-started)*1000>=self.work_ms*.25:break
                self._maintenance_cursor%=len(orbs);orb=orbs[self._maintenance_cursor];self._maintenance_cursor+=1
                if orb.alive and orb.merge_pending and now>=orb.merge_at:self._merge(orb)
            if self._dirty or self._pending_xp:await self._publish()
            players=set()
            for orb in self._items.values():
                if now<orb.retry_at:continue
                nearby=[p for p in orb.instance.players if self._touching(p,orb)]
                players.update(nearby);orb.retry_at=now+.05 if nearby else math.inf
            players=tuple(players)
            for start in range(0,len(players),16):
                await asyncio.gather(*(self._pickup_player(player) for player in players[start:start+16]))
        finally:_RUNNING.reset(token)

    def _work(self):return bool(self._items or self._pending_xp or self._cooldowns or self._dirty)
    def _schedule(self):
        self._wake.set()
        if self._active and self.auto_tick and self._work() and self._worker is None and not self.worker_error:
            self._worker=asyncio.create_task(self._run(),name='experience-orbs')
    def _delay(self):
        now=self.clock();delay=.05 if self._moving else self.lifetime
        if self._dirty or self._pending_xp:delay=.01
        for until in self._cooldowns.values():delay=min(delay,until-now)
        for orb in self._items.values():
            delay=min(delay,orb.expires_at-now,orb.retry_at-now)
            if orb.merge_pending:delay=min(delay,orb.merge_at-now)
        return max(.01,delay)
    async def _run(self):
        current=asyncio.current_task()
        try:
            while self._active and self._work():
                self._wake.clear();await self.tick()
                if not self._active or not self._work():break
                timer=self._timer=asyncio.get_running_loop().call_later(self._delay(),self._wake.set)
                try:await self._wake.wait()
                finally:timer.cancel();self._timer=None
        except Exception as error:self.worker_error=f'{type(error).__name__}: {error}'
        finally:
            if self._worker is current:self._worker=None
    def resume(self):self.worker_error=None;self._schedule()

    async def on_view(self,event):
        for orb in self._near(event.player.instance,*event.player.position):
            if self._touching(event.player,orb):orb.retry_at=self.clock()
        await self._refresh_viewer(event.player);await self._pickup_player(event.player);self._schedule()
    async def on_position(self,event):
        if self.physics:
            for orb in self._near(event.player.instance,*event.player.position,radius=2):
                if sum((orb.position[i]-event.player.position[i])**2 for i in range(3))<=64:
                    orb.resting=False;orb.retry_at=self.clock();self._activate(orb)
        await self.on_view(event);self._schedule()
    def on_blocks(self,event):
        if not self.physics:return
        for pos,old,new in event.changes:
            for orb in self._near(event.instance,*pos):orb.resting=False;self._activate(orb)
        self._schedule()
    async def on_leave(self,event):
        viewer=self._viewers.pop(event.player,None)
        if viewer is not None:viewer.seen.clear()
        self._pending_xp.discard(event.player);self._cooldowns.pop(event.player,None)
        for orb in self._items.values():
            if orb.following is event.player:orb.following=None
    async def on_reset(self,event):
        viewer=self._viewers.get(event.player)
        if viewer is not None:
            if _WRITER.get()==(self,event.player) and viewer.lock.locked():
                viewer.seen.clear();self._viewers.pop(event.player,None);await event.player.connection.close()
            else:
                async with viewer.lock:viewer.seen.clear();self._viewers.pop(event.player,None)
        self._cooldowns.pop(event.player,None)
    async def close(self):
        self._active=False;self._epoch+=1;self._unwatch();self._wake.set();self._reserved=0;self._prepared.clear();self._merge_reserved.clear()
        worker=self._worker
        if worker is not None and worker is not asyncio.current_task() and _RUNNING.get() is not self:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
        writer=_WRITER.get()
        xp_writer=_XP_WRITER.get()
        if xp_writer is not None and xp_writer[0] is self.vitals:
            await xp_writer[1].connection.close();self._pending_xp.discard(xp_writer[1])
        for player,viewer in tuple(self._viewers.items()):
            if writer is not None and writer[0] is self and viewer.lock.locked():
                await player.connection.close();viewer.seen.clear();self._viewers.pop(player,None)
        for orb in tuple(self._items.values()):self._retire(orb)
        try:await self._publish()
        finally:
            self._viewers.clear();self._cells.clear();self._moving.clear();self._cooldowns.clear();self._pending_xp.clear()
            self._collecting.clear();self._dirty=False
