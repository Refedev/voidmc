"""Optional bounded Overworld spawning for configured hostile species."""
import asyncio
from contextvars import ContextVar
import math
import random
import time

from ..events import (NaturalSpawnEvent,PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,
    PlayerViewEvent,PlayerWorldResetEvent,PlayerVitalsEvent,EntityDeathEvent,GameRulesChangedEvent)
from ..gamerules import world_game_rule
from ..world.spawning import spawning_data
from ..world.item_physics import ItemPhysics
from ..world.experience import f32

_ACTION=ContextVar('natural_spawn_action',default=None)


class ZombieSpawningModule:
    """Native hostile block/biome/light checks, bounded application scheduling.

    Activates with survival/adventure players. NaturalSpawner's entire native
    category/chunk-ticket/population system is not reproduced. Candidate Y uses
    the whole column range, not only the surface. Unsupported monster selections
    are skipped, preserving each enabled species' native biome share.
    """
    def __init__(self,zombies,lighting,*instances,max_entities=8,max_per_instance=8,
                 max_pending=4,groups=8,radius=64,interval=.5,work_ms=3.,auto_tick=True,
                 random_source=None,skeletons=None,creepers=None):
        for name,value,lo,hi in (('max_entities',max_entities,0,256),('max_per_instance',max_per_instance,0,256),
            ('max_pending',max_pending,1,64),('groups',groups,1,64),('radius',radius,25,128)):
            if type(value) is not int or not lo<=value<=hi:raise ValueError(name+' outside limits')
        if not math.isfinite(interval) or not .1<=interval<=60:raise ValueError('interval must be .1..60')
        if not math.isfinite(work_ms) or not .1<=work_ms<=20:raise ValueError('work_ms must be .1..20')
        self.zombies,self.entities,self.lighting=zombies,zombies.entities,lighting
        self.skeletons,self.creepers=skeletons,creepers
        self.max_entities,self.max_per_instance,self.max_pending=max_entities,max_per_instance,max_pending
        self.groups,self.radius,self.interval,self.work_ms=groups,radius,interval,work_ms
        self.auto_tick=bool(auto_tick);self.random=random_source if random_source is not None else random.Random()
        self._requested=instances;self._selected=set();self._rules={};self._owned=set();self._reserved={};self._pending=0
        self._worker=None;self._active=False;self._ticking=False;self._context=None;self._epoch=0
        self.worker_error=None;self.data=None;self._collision=None

    def setup(self,context):
        if self._active or not self.zombies._active or self.zombies._context.server is not context.server or not self.lighting._active or self.lighting.server is not context.server:
            raise ValueError('install matching zombie and lighting providers first')
        if getattr(self.zombies,'_natural_spawner',None) is not None:raise ValueError('zombie provider already has a natural spawner')
        self.data=spawning_data();self._collision=ItemPhysics(.6,1.95)
        self._policies={'zombie':self.zombies}
        self._size={'zombie':(.6,1.95)}
        self._health={'zombie':self.zombies.data['max_health']}
        self._weights={}
        parents=[self.zombies._context,self.lighting._context]
        for kind,policy in (('skeleton',self.skeletons),('creeper',self.creepers)):
            if policy is None:
                continue
            if not policy._active or policy.motion is not self.zombies.motion or policy.vitals is not self.zombies.vitals:
                raise ValueError(f'install a {kind} provider with the same motion and vitals first')
            self._policies[kind]=policy
            self._size[kind]=tuple(f32(v) for v in policy.data['dimensions'][:2])
            self._health[kind]=policy.max_health
            self._weights[kind]=policy.data['weights']
            parents.append(policy._context)
        self._active=True;self._context=context;self._epoch+=1
        self.zombies._natural_spawner=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        for parent in parents:context.add_cleanup(parent.add_async_cleanup(context.aclose))
        selected=self._requested or tuple(w for w in context.server.instances.values()
            if w.lighting is self.lighting and w.encoder.dimension in ('minecraft:overworld','minecraft:overworld_caves'))
        if len(selected)>64:raise ValueError('at most64 selected instances')
        for world in selected:self.attach(context.server.instances[world] if isinstance(world,str) else world)
        self._requested=tuple(self._selected)
        context.add_cleanup(self.entities.observe_removals(self.on_remove))
        for event in (PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,PlayerViewEvent,PlayerWorldResetEvent,PlayerVitalsEvent):
            context.on(event,self.on_player)
        context.on(EntityDeathEvent,self.on_death)
        context.on(GameRulesChangedEvent,self.on_rules)

    def _clear(self):
        self._active=False
        if getattr(self.zombies,'_natural_spawner',None) is self:self.zombies._natural_spawner=None

    def attach(self,world):
        if not self._active or self.entities.server.instances.get(world.name) is not world or world.lighting is not self.lighting:
            raise ValueError('current light-enabled instance required')
        if world.encoder.dimension not in ('minecraft:overworld','minecraft:overworld_caves'):
            raise ValueError('this policy supports Overworld hostile spawning')
        if len(self._selected)>=64 and world.name not in self._selected:raise MemoryError('selected instance limit')
        self._selected.add(world.name)
        dimension=world.encoder.dimension
        if dimension not in self._rules:
            node=world.server.registries.entry('minecraft:dimension_type',dimension)['value']
            light=node['monster_spawn_light_level']['value']
            if isinstance(light,int):low=high=light
            elif light['type']['value']=='minecraft:uniform':
                low,high=light['min_inclusive']['value'],light['max_inclusive']['value']
            else:raise ValueError('unsupported native monster light provider')
            limit=node['monster_spawn_block_light_limit']['value']
            if not 0<=low<=high<=15 or not 0<=limit<=15:raise ValueError('invalid monster light rule')
            self._rules[dimension]=(limit,low,high)

    def _world(self,world):
        return (self._active and world.name in self._selected and self.entities._active and self.zombies._active
            and self.lighting._active and world.lighting is self.lighting
            and self.entities.server.instances.get(world.name) is world
            and world_game_rule(world, 'spawn_mobs', True) and world_game_rule(world, 'spawn_monsters', True))

    def _player(self,player):
        return self._world(player.instance) and player.game_mode in (0,2) and player.can_interact and self.zombies.vitals.can_act(player) and self.zombies.vitals.difficulty!=0

    def _population(self,world):
        return sum(e.instance is world and not e.dead and e.kind.name in self._policies for e in self.entities._entities.values())

    def _capacity(self,world,*,reserved=False,kind=None):
        pending=self._pending-(1 if reserved else 0)
        local=self._reserved.get(world.name,0)-(1 if reserved else 0)
        policies=self._policies.values() if kind is None else (self._policies[kind],)
        return (len(self._owned)+pending<self.max_entities and self._population(world)+local<self.max_per_instance
            and len(self.entities._entities)<self.entities.max_entities
            and any(len(policy._brains)<policy.max_entities for policy in policies)
            and len(self.zombies.motion._bodies)<self.zombies.motion.max_entities)

    def _place(self,player,position,kind=None):
        world=player.instance
        if not self._player(player) or not self._capacity(world,reserved=True,kind=kind):return False
        x,y,z=position;encoder=world.encoder
        if any(type(v) is not int for v in position) or not encoder.min_y<y<encoder.min_y+encoder.height-1 or not abs(x)<29999999 or not abs(z)<29999999:return False
        if not player.has_chunk(x//16,z//16):return False
        point=(x+.5,float(y),z+.5)
        closest=math.inf
        for other in world.players:
            if other.game_mode==3 or other.connection.closing:continue
            distance=sum((a-b)**2 for a,b in zip(other.position,point));closest=min(closest,distance)
            if distance<=576:return False
        if closest>128**2:return False
        spawn=tuple(math.floor(v)+.5 for v in world.spawn)
        if sum((a-b)**2 for a,b in zip(spawn,point))<576:return False
        flags=self.data.flags
        if not flags[world.get_block(x,y-1,z)]&1 or not flags[world.get_block(x,y,z)]&2 or not flags[world.get_block(x,y+1,z)]&2:return False
        width,height=self._size[kind or 'zombie'];r=width/2
        body=(point[0]-r,y,point[2]-r,point[0]+r,y+height,point[2]+r)
        if not self._collision.clear(world,body,{}):return False
        for entity in self.entities._entities.values():
            if entity.instance is not world or entity.dead:continue
            ex,ey,ez=entity.position;r=entity.width/2
            if self._collision.overlaps(body,(ex-r,ey,ez-r,ex+r,ey+entity.height,ez+r)):return False
        return True

    async def try_spawn(self,player,position):
        """Try one candidate with all rules and a bounded pending reservation."""
        position=tuple(position)
        if len(position)!=3 or not self._player(player) or self._pending>=self.max_pending:return None
        world=player.instance
        if not self._capacity(world):return None
        epoch=self._epoch;self._pending+=1;self._reserved[world.name]=self._reserved.get(world.name,0)+1
        token=_ACTION.set(self)
        try:
            if not self._place(player,position):return None
            x,y,z=position;biome=world.get_biome(x,y,z)
            name=next((name for name,identity in world.encoder.biome_ids.items() if identity==biome),None)
            weight,total,_,_=self.data.biomes.get(name,(0,0,0,0))
            if not total or not (weight or any(weights.get(name,0) for weights in self._weights.values())):return None
            selection=self.random.randrange(total)
            kind='zombie'
            if selection>=weight:
                for kind,weights in self._weights.items():
                    weight+=weights.get(name,0)
                    if selection<weight:
                        break
                else:
                    return None
            policy=self._policies[kind]
            if self._weights and not self._place(player,position,kind):return None
            revision=self.lighting.revision;encoder=world.encoder
            try:sky,block=await self.lighting.levels(world,x,y,z)
            except MemoryError:return None
            except RuntimeError:
                if not self._active:return None
                raise
            if not self._world(world) or self.lighting.revision!=revision or player.instance is not world:return None
            sky_roll=self.random.randrange(32);limit,low,high=self._rules[encoder.dimension]
            if sky>sky_roll or block>limit:return None
            threshold=self.random.randint(low,high)
            def valid():
                if not (self._epoch==epoch and player.instance is world and world.encoder is encoder and self._world(world)
                        and self.lighting.revision==revision and self._place(player,position,kind)):
                    return False
                weather = getattr(world.server, '_weather', None)
                # Monster.isDarkEnoughToSpawn uses fixed sky subtraction during thunderstorms.
                darken = 10 if weather is not None and weather.snapshot(world).thundering else self.data.sky_darken(world.time_snapshot()[0])
                return max(block,sky-darken)<=threshold
            if not valid():return None
            if world.server.events.has(NaturalSpawnEvent):
                event=await world.server.events.emit(NaturalSpawnEvent(world,position,kind,player))
                if event.cancelled or (event.instance,event.position,event.kind,event.player)!=(world,position,kind,player):return None
            if not valid():return None
            entity=self.entities.create(world,kind,(x+.5,float(y),z+.5),max_health=self._health[kind])
            try:policy.track(entity)
            except BaseException:self.entities._retire(entity);raise
            self._owned.add(entity)
            await self.entities.refresh(instance=world)
            return entity
        finally:
            _ACTION.reset(token)
            if self._epoch==epoch:
                self._pending-=1;left=self._reserved[world.name]-1
                if left:self._reserved[world.name]=left
                else:self._reserved.pop(world.name)
                if not self._reserved:self._reserved.clear()

    def on_remove(self,entity):self._owned.discard(entity);self._ensure_worker()
    def on_death(self,event):self.on_remove(event.entity)
    def on_player(self,event):
        if isinstance(event,PlayerLeaveEvent) or self._player(event.player):self._ensure_worker()

    def on_rules(self,event):
        if event.instance.name in self._selected and ('spawn_mobs' in event.names or 'spawn_monsters' in event.names):
            self._ensure_worker()

    def _players(self):
        if not self._active:return ()
        return tuple(p for name in self._selected if (w:=self.entities.server.instances.get(name)) is not None for p in w.players if self._player(p))

    async def tick(self):
        if not self._active or self._ticking:return 0
        self._ticking=True;spawned=0;started=time.perf_counter()
        try:
            worlds=set()
            for entity in tuple(self._owned):
                if not self.entities.contains(entity) or entity.dead:self._owned.discard(entity);continue
                peers=tuple(p for p in entity.instance.players if p.game_mode!=3 and not p.connection.closing)
                if not peers or min(sum((a-b)**2 for a,b in zip(p.position,entity.position)) for p in peers)>128**2:
                    self.entities._retire(entity);worlds.add(entity.instance)
            for world in worlds:await self.entities.refresh(instance=world)
            players=self._players()
            if not players:return 0
            for _ in range(self.groups):
                if not self._active or len(self._owned)+self._pending>=self.max_entities:break
                if (time.perf_counter()-started)*1000>=self.work_ms:
                    await asyncio.sleep(0);started=time.perf_counter()
                player=self.random.choice(players);world=player.instance
                if not self._player(player):continue
                if not self._capacity(world):continue
                x=math.floor(player.position[0])+self.random.randint(-self.radius,self.radius)
                z=math.floor(player.position[2])+self.random.randint(-self.radius,self.radius)
                if not abs(x)<29999999 or not abs(z)<29999999 or not player.has_chunk(x//16,z//16):continue
                blocks=world._read_blocks(x//16,z//16)
                upper=min(world.encoder.min_y+world.encoder.height-1,blocks.get_height(x%16,z%16)+1)
                y=self.random.randint(world.encoder.min_y,upper)
                for _ in range(12):
                    if not self._active:break
                    if (time.perf_counter()-started)*1000>=self.work_ms:
                        await asyncio.sleep(0);started=time.perf_counter()
                    if await self.try_spawn(player,(x,y,z)) is not None:spawned+=1;break
                    x+=self.random.randint(-5,5);z+=self.random.randint(-5,5)
                    y=max(world.encoder.min_y,min(upper,y+self.random.randint(-1,1)))
            return spawned
        finally:self._ticking=False

    def _ensure_worker(self):
        if self._active and self.auto_tick and self.worker_error is None and self._worker is None and (self._owned or (self.max_entities and self.max_per_instance and self._players())):
            try:loop=asyncio.get_running_loop()
            except RuntimeError:return
            self._worker=loop.create_task(self._run(),name='natural-zombie-spawning');self._worker.add_done_callback(self._finished)

    def _finished(self,task):
        if self._worker is task:
            self._worker=None
            if task.cancelled() and self._active:self.worker_error='CancelledError: spawning worker cancelled'

    async def _run(self):
        try:
            while self._active and self.auto_tick and (self._owned or self._players()):
                await self.tick()
                if self._active and (self._owned or self._players()):await asyncio.sleep(self.interval)
        except asyncio.CancelledError:
            if self._active:self.worker_error='CancelledError: spawning worker cancelled'
            raise
        except Exception as error:
            self.worker_error=f'{type(error).__name__}: {error}'
            from ..log import get_logger
            get_logger('spawning').exception('Natural spawning stopped; use resume() after repair')
        finally:self._worker=None

    def resume(self):self.worker_error=None;self._ensure_worker()

    async def close(self):
        self._clear();self._epoch+=1;worker=self._worker
        reentrant=self.entities._sending.get(asyncio.current_task())
        if worker is not None and worker is not asyncio.current_task() and _ACTION.get() is not self and reentrant is None:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
            if self._worker is worker:self._worker=None
        if reentrant is not None:self.entities._viewers.pop(reentrant,None);await reentrant.connection.close()
        worlds=set()
        for entity in tuple(self._owned):
            if self.entities._retire(entity):worlds.add(entity.instance)
        self._owned.clear();self._reserved.clear();self._pending=0
        for world in worlds:await self.entities.refresh(instance=world)
        self._selected.clear();self._rules.clear()
