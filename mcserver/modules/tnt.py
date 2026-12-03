"""Optional bounded TNT priming, ticking, replication and chain reactions."""
import asyncio
from contextvars import ContextVar
from itertools import islice
import math
import random
import time
import uuid

from ..events import (BlockInteractEvent, BlocksChangedEvent, PlayerJoinEvent,
                      PlayerLeaveEvent, PlayerViewEvent, PlayerWorldResetEvent)
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..log import get_logger
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import EntityMetadata
from ..world.durability import damage_stack
from ..world.experience import f32
from ..world.item_physics import ItemPhysics
from ..world.tnt import initial_velocity, move_tnt, tnt_data
from .block_interaction import broadcast_changes
from .block_rules import BlockPlan, _Context
from .entity_replication import EntityReplication, _WRITER
from .inventory import snapshot
from .item_damage import publish_equipment_damage


_ACTION = ContextVar('tnt_action',default=None)


class PrimedTnt:
    __slots__ = ('entity_id','uuid','instance','_owner','owner_id','x','y','z','vx','vy','vz',
                 'fuse','on_ground','alive','key')
    # Shared replication also handles item pickups. These records never use them.
    serial = taken_count = 0
    taken_by = None
    is_primed_tnt = True

    def __init__(self, service, world, position, owner_id, fuse):
        self.entity_id = service.server.next_entity_id()
        self.uuid = uuid.uuid4()
        self.instance,self._owner,self.owner_id = world,service,owner_id
        x,y,z = position
        self.x,self.y,self.z = x+.5,float(y),z+.5
        self.vx,self.vy,self.vz = initial_velocity(service.rng)
        self.fuse,self.on_ground,self.alive,self.key = fuse,False,False,None

    @property
    def position(self):
        return self.x,self.y,self.z

    @property
    def velocity(self):
        return self.vx,self.vy,self.vz

    @property
    def payload(self):
        return self.fuse

    @property
    def dead(self):
        return not self.alive


class _PrimeBatch:
    __slots__ = ('service','world','actors','epoch','quiet','done','committed')

    def __init__(self, service, world, records, source, chain):
        self.service,self.world,self.epoch = service,world,service._epoch
        self.done = self.committed = False
        self.quiet = chain
        fuse = service._data['fuse']
        owner_id = source.entity_id if source is not None else 0
        actors = []
        for pos in records:
            actor = PrimedTnt(service,world,pos,owner_id,fuse)
            if chain:
                actor.fuse = fuse//8+service.rng.randrange(fuse//4)
            actors.append(actor)
        self.actors = tuple(actors)

    def valid(self):
        service = self.service
        return not self.done and self.epoch==service._epoch and service.enabled(self.world)

    def commit(self):
        if not self.valid():
            raise RuntimeError('TNT reservation expired')
        service = self.service
        service._reserved -= len(self.actors)
        self.done = self.committed = True
        for actor in self.actors:
            actor.alive = True
            service._items[actor.entity_id] = actor
            service._index(actor)
        service._scene_version += 1
        service._watch()
        service._ensure_worker()

    def abort(self):
        if not self.done:
            self.done = True
            if self.epoch==self.service._epoch:
                self.service._reserved -= len(self.actors)

    async def publish(self):
        if self.committed and self.service._world(self.world):
            await self.service.refresh(instance=self.world)
            if not self.quiet:
                for actor in self.actors:
                    if self.service.contains(actor):
                        await self.service._sound(self.world,actor.position)


class TntModule(EntityReplication):
    """One lazy motion/fuse worker. Terrain and damage come from ExplosionsModule."""
    def __init__(self, explosions, *, max_primed=64, max_visible=64, max_checks=512,
                 work_ms=3., auto_tick=True, write_timeout=.25, rng=None):
        for name,value,maximum in (('max_primed',max_primed,256),('max_visible',max_visible,256),
                                   ('max_checks',max_checks,4096)):
            if type(value) is not int or not 1<=value<=maximum:
                raise ValueError(name+' outside limits')
        if not math.isfinite(work_ms) or not .25<=work_ms<=20 or not math.isfinite(write_timeout) or write_timeout<=0:
            raise ValueError('invalid TNT scheduling limits')
        self.explosions,self.vitals = explosions,explosions.vitals
        self.max_items,self.max_visible,self.max_checks = max_primed,max_visible,max_checks
        self.auto_tick,self.write_timeout,self.work_seconds = bool(auto_tick),write_timeout,work_ms/1000
        self.rng = random.Random() if rng is None else rng
        self._items,self._cells,self._viewers,self._checks = {},{},{},{}
        self._watchers = []
        self._active = self._ticking = False
        self._scene_version = self._reserved = self._epoch = self._tick = 0
        self._context = self._worker = self.server = None
        self.worker_error = None
        self.capacity_hits = 0

    def setup(self, context):
        if self._context is not None or not self.explosions._active or self.explosions.server is not context.server:
            raise ValueError('install the matching explosion provider first')
        if getattr(context.server,'_tnt',None) is not None:
            raise ValueError('TNT provider already installed')
        native = tnt_data()
        self._data = dict(native,entity_type=native['type'])
        self.states = frozenset(native['states'])
        self._unstable = native['states'][1]
        self.width,self.height = (f32(value) for value in native['dimensions'])
        self.physics = ItemPhysics(self.width,self.height)
        items = game_data()
        self._flint,self._fire_charge = (items.item_id(name) for name in ('flint_and_steel','fire_charge'))
        self._unbreaking = context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        self.server,self._context,self._active = context.server,context,True
        self.server._tnt = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.explosions._context.add_async_cleanup(context.aclose))
        context.on(BlockInteractEvent,self._on_break)
        context.on(PlayerLeaveEvent,self._on_leave)
        context.on(PlayerWorldResetEvent,self._on_reset)

    def _clear(self):
        self._active = False
        self._unwatch()
        if getattr(self.server,'_tnt',None) is self:
            del self.server._tnt

    def _world(self, world):
        return self._active and not self._context._closed and self.server.instances.get(world.name) is world

    def enabled(self, world):
        return self._world(world) and world_game_rule(world,'tnt_explodes',True)

    def contains(self, actor):
        return self._active and actor.alive and self._items.get(actor.entity_id) is actor

    @property
    def primed(self):
        return tuple(self._items.values())

    @staticmethod
    def _live(player):
        return player.connection.play_joined and not player.connection.closing

    def _metadata(self, actor, fuse):
        key,kind,state_key,state_kind = self._data['metadata']
        return EntityMetadata(actor.entity_id,((key,kind,fuse),(state_key,state_kind,self._data['states'][0])))

    def _index(self, actor):
        key = actor.instance,math.floor(actor.x)//4,math.floor(actor.y)//4,math.floor(actor.z)//4
        if key!=actor.key:
            self._unindex(actor)
            self._cells.setdefault(key,set()).add(actor.entity_id)
            actor.key = key

    def _unindex(self, actor):
        if actor.key is not None:
            members = self._cells[actor.key]
            members.discard(actor.entity_id)
            if not members:
                del self._cells[actor.key]
            actor.key = None

    def _retire(self, actor):
        if self._items.pop(actor.entity_id,None) is not actor:
            return False
        self._unindex(actor)
        actor.alive = False
        self._scene_version += 1
        self._watch()
        return True

    def _watch(self):
        if self._active and self._items and not self._watchers:
            for kind in (PlayerJoinEvent,PlayerViewEvent):
                self._watchers.append(self.server.events.on(kind,self._on_view))
        elif not self._items:
            self._unwatch()

    def _unwatch(self):
        for unwatch in self._watchers:
            unwatch()
        self._watchers.clear()

    async def _on_view(self, event):
        await self._refresh_viewer(event.player)

    def _on_leave(self, event):
        self._viewers.pop(event.player,None)

    async def _on_reset(self, event):
        if event.player in self._viewers:
            await self._refresh_viewer(event.player)

    def reserve(self, world, positions, *, source=None, chain=False):
        if not self.enabled(world):
            return None
        available = max(0,self.max_items-len(self._items)-self._reserved)
        positions = tuple(islice(positions,available+1))
        if len(positions)>available:
            raise MemoryError('primed TNT capacity reached')
        if not positions:
            return None
        if source is not None and not self.vitals._valid_attacker(source,world):
            source = None
        batch = _PrimeBatch(self,world,positions,source,chain)
        self._reserved += len(positions)
        return batch

    async def prime(self, world, position, *, source=None):
        """Prime one existing TNT block with an atomic block/entity commit."""
        position = tuple(position)
        if not self.enabled(world):
            return None
        state = world.get_block(*position)
        if state not in self.states:
            return None
        batch = self.reserve(world,(position,),source=source)
        try:
            if not batch.valid() or not world.set_blocks(((*position,0,False),),expected={position:state}):
                return None
            batch.commit()
            try:
                try:
                    if self.server.events.has(BlocksChangedEvent):
                        await self.server.events.emit(BlocksChangedEvent(world,((position,state,0),)))
                finally:
                    await broadcast_changes(world,{position:world.get_block(*position)},previous={position:state})
            finally:
                await batch.publish()
            return batch.actors[0]
        finally:
            batch.abort()

    async def use(self, actions, player, inv, item, slot, pos, hand):
        if item is None or item.item_id not in (self._flint,self._fire_charge) or player.game_mode not in (0,1):
            return False
        world = player.instance
        if world.get_block(*pos) not in self.states:
            return False
        if not self.enabled(world):
            await actions.correct(player,pos)
            return True
        ctx = _Context(world)
        ctx.put(pos,0)
        plan = BlockPlan(ctx,'interact',(pos,))
        before = snapshot(inv)
        if player.game_mode==1:
            after = item
        elif item.item_id==self._flint:
            maximum = actions.data.item_info(item.item_id)[0]
            after = damage_stack(item,1,maximum,self._unbreaking,self.rng)
        else:
            after = item.with_count(item.count-1) if item.count>1 else None
        mode = player.game_mode
        epoch = player.movement_epoch
        position = player.position
        def valid():
            return (self.enabled(world) and player.instance is world and actions.inventories.get(player) is inv
                    and snapshot(inv)==before and player.game_mode==mode and player.movement_epoch==epoch
                    and player.position==position)
        async def resources(_):
            if not valid():
                return None
            try:
                return self.reserve(world,(pos,),source=player)
            except MemoryError:
                self.capacity_hits += 1
                return None
        changed = False
        def commit():
            nonlocal changed
            if after!=item:
                inv.slots[slot] = after
                inv.bump()
                changed = True
        try:
            await actions._commit_plan(player,plan,guard=valid,resources=resources,on_commit=commit,
                                       used_item=item.item_id)
        finally:
            if changed and after is None and item.item_id==self._flint:
                await publish_equipment_damage(actions.inventory,player,((slot,True,48 if hand else 47),))
            elif changed:
                await actions.inventory.refresh_inventory(player)
        return True

    def _on_break(self, event):
        if event.cancelled or event.action!='break' or event.player.game_mode==1:
            return
        world = event.player.instance
        if not self.enabled(world) or not any(pos==event.position and old==self._unstable and new==0
                                               for pos,old,new in event.changes):
            return
        try:
            batch = self.reserve(world,(event.position,))
        except MemoryError:
            self.capacity_hits += 1
            event.cancelled = True
            return
        if batch is not None:
            try:
                event.add_effect(batch)
            except BaseException:
                batch.abort()
                raise

    def power_check(self, world, position):
        if not self.enabled(world):
            return
        key = world,position
        if key not in self._checks:
            if len(self._checks)>=self.max_checks:
                self.capacity_hits += 1
                return
            self._checks[key] = None
        self._ensure_worker()

    async def _check_power(self, world, position):
        redstone = getattr(self.server,'_redstone',None)
        if redstone is None or not redstone._live(world) or not self.enabled(world):
            return
        if len(self._items)+self._reserved>=self.max_items:
            self.power_check(world,position)
            return
        if world.get_block(*position) in self.states and redstone.powered_at(world,position):
            try:
                await self.prime(world,position)
            except MemoryError:
                self.capacity_hits += 1

    def owner(self, actor):
        if actor.owner_id:
            for player in actor.instance.players:
                if player.entity_id==actor.owner_id and self._live(player):
                    return player
            if self.explosions.entities is not None:
                entity = self.explosions.entities.get(actor.owner_id)
                if entity is not None and self.vitals._valid_attacker(entity,actor.instance):
                    return entity
        return None

    def push(self, actor, vector):
        if self.contains(actor) and any(vector):
            actor.vx,actor.vy,actor.vz = (max(-4.,min(4.,a+b)) for a,b in zip(actor.velocity,vector))
            self._scene_version += 1

    async def _sound(self, world, point):
        name,category,radius = self._data['sound']
        peers = tuple(p for p in world.players if self._live(p) and p.instance is world
                      and math.dist(p.position,point)<radius)
        packet = NamedSound(name,category,point)
        for start in range(0,len(peers),16):
            await asyncio.gather(*(self._send(p,packet) for p in peers[start:start+16]))

    async def _explode(self, actor):
        if self.enabled(actor.instance):
            if self.explosions._pending>=self.explosions.max_pending:
                return
            try:
                center = actor.x,actor.y+self.height*.0625,actor.z
                await self.explosions.explode(actor.instance,center,self._data['radius'],
                                              source=self.owner(actor),direct=actor)
            except MemoryError:
                self.capacity_hits += 1
            finally:
                self._retire(actor)
        else:
            self._retire(actor)

    async def tick(self):
        if self._ticking or not self._active:
            return 0
        self._ticking = True
        token = _ACTION.set(self)
        self._tick += 1
        moved = self._tick%self._data['interval']==0
        checks = tuple(islice(self._checks,64))
        check_deadline = time.perf_counter()+self.work_seconds
        changed,cache = set(),{}
        count = 0
        try:
            actors = tuple(self._items.values())
            for world,position in checks:
                self._checks.pop((world,position),None)
                if time.perf_counter()>=check_deadline:
                    await asyncio.sleep(0)
                    check_deadline = time.perf_counter()+self.work_seconds
                await self._check_power(world,position)
            for actor in actors:
                if not self.contains(actor):
                    continue
                if time.perf_counter()>=check_deadline:
                    cache.clear()
                    await asyncio.sleep(0)
                    check_deadline = time.perf_counter()+self.work_seconds
                if not self.contains(actor):
                    continue
                world = actor.instance
                if not self._world(world) or actor.y<world.encoder.min_y-64:
                    self._retire(actor)
                    changed.add(world)
                    continue
                count += 1
                if actor.fuse>0:
                    old_chunk = math.floor(actor.x)//16,math.floor(actor.z)//16
                    point,velocity,actor.on_ground = move_tnt(
                        self.physics,world,actor.position,actor.velocity,self._data['gravity'],cache)
                    actor.x,actor.y,actor.z = point
                    actor.vx,actor.vy,actor.vz = velocity
                    actor.fuse -= 1
                    self._index(actor)
                    self._scene_version += 1
                    if moved or old_chunk!=(math.floor(actor.x)//16,math.floor(actor.z)//16):
                        changed.add(world)
                if not actor.fuse:
                    cache.clear()
                    changed.add(world)
                    await self._explode(actor)
            return count
        finally:
            try:
                cache.clear()
                for world in changed:
                    if self._active:
                        await self.refresh(instance=world)
            finally:
                _ACTION.reset(token)
                self._ticking = False

    def _ensure_worker(self):
        if not (self._active and self.auto_tick and self.worker_error is None and self._worker is None
                and (self._items or self._checks)):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(),name='primed-tnt')
        self._worker.add_done_callback(self._finished)

    def _finished(self, task):
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = 'CancelledError: TNT worker cancelled'

    async def _run(self):
        try:
            while self._active and (self._items or self._checks):
                start = time.perf_counter()
                await self.tick()
                if self._items or self._checks:
                    await asyncio.sleep(max(0.,.05-(time.perf_counter()-start)))
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = 'CancelledError: TNT worker cancelled'
            raise
        except Exception as error:
            self.worker_error = f'{type(error).__name__}: {error}'
            get_logger('tnt').exception('TNT worker stopped; use resume() after repair')
        finally:
            self._worker = None

    def resume(self):
        self.worker_error = None
        self._ensure_worker()

    async def close(self):
        self._clear()
        self._epoch += 1
        self._reserved = 0
        self._checks.clear()
        writer = _WRITER.get()
        reentrant = writer is not None and writer[0] is self
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task() and _ACTION.get() is not self and not reentrant:
            worker.cancel()
            await asyncio.gather(worker,return_exceptions=True)
        if reentrant:
            self._viewers.pop(writer[1],None)
            await writer[1].connection.close()
        for actor in tuple(self._items.values()):
            self._retire(actor)
        await self.refresh()
        self._viewers.clear()
