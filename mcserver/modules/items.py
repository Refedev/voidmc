"""Bounded opt-in dropped items, replication, motion and canonical pickup.

No worker exists with an empty store. Resting items sleep until a real deadline
or a movement/inventory/block notification; no always-running world tick.
"""
import asyncio
import json
import math
from pathlib import Path
import time
import uuid

from ..events import (ItemDropEvent,ItemPickupEvent,InventoryChangeEvent,PlayerJoinEvent,
    PlayerLeaveEvent,PlayerViewEvent,PlayerPositionEvent,BlocksChangedEvent,PlayerWorldResetEvent)
from ..protocol.packets.entities import (SpawnEntity,EntityMetadata,RemoveEntities,
    EntityMove,EntityVelocity,EntityPositionSync,CollectItem)
from ..protocol.packets.gameplay import ItemStack
from ..statistics import award_stat
from .inventory import copy_inventory,snapshot
from .entity_replication import EntityReplication


class ItemEntity:
    __slots__=('entity_id','uuid','instance','_stack','x','y','z','vx','vy','vz',
        'on_ground','alive','ready_at','expires_at','resting','picking','serial',
        'taken_by','taken_count','key','last_physics','merge_pending','merge_at','retry_at','moving_slot')

    def __init__(self,entity_id,instance,stack,position,velocity,now,delay,lifetime,physics):
        self.entity_id,self.uuid,self.instance=entity_id,uuid.uuid4(),instance
        self._stack=stack;self.x,self.y,self.z=position;self.vx,self.vy,self.vz=velocity
        self.on_ground=False;self.alive=True
        self.ready_at,self.expires_at=now+delay,now+lifetime
        self.resting=not physics;self.picking=False;self.serial=0
        self.taken_by=None;self.taken_count=0;self.key=None
        self.last_physics=now;self.merge_pending=True;self.merge_at=now+.5
        self.retry_at=self.ready_at;self.moving_slot=-1

    @property
    def stack(self):return self._stack
    @property
    def payload(self):return self._stack
    @property
    def position(self):return self.x,self.y,self.z
    @property
    def velocity(self):return self.vx,self.vy,self.vz








class _CarriedDrop:
    """One existing item slot, temporarily outside the spatial and pickup indices."""
    __slots__ = ('module', 'item', 'epoch')

    def __init__(self, module, item):
        self.module, self.item, self.epoch = module, item, module._epoch

    def release(self, position):
        module, item = self.module, self.item
        if item is None:
            return False
        self.item = None
        if not module._active or module._epoch != self.epoch:
            return False
        module._reserved -= 1
        now = module.clock()
        if (item.expires_at <= now or
                module.server.instances.get(item.instance.name) is not item.instance):
            return False
        item.alive = True
        item.retry_at = now
        module._items[item.entity_id] = item
        module._relocate(item, position, (0., .1, 0.))
        module._last_sync = -math.inf
        module._watch()
        module._ensure_worker()
        return True


class DropBatch:
    """An explicit reservation. Commit is synchronous; publish does network IO."""
    __slots__=('module','instance','specs','delay','lifetime','epoch','done','committed','entities')
    def __init__(self,module,instance,specs,delay,lifetime):
        self.module,self.instance,self.specs=module,instance,specs
        self.delay,self.lifetime,self.epoch=delay,lifetime,module._epoch
        self.done=False;self.committed=False;self.entities=()
    def valid(self):
        return (not self.done and self.module._active and self.epoch==self.module._epoch and
                self.module.server.instances.get(self.instance.name) is self.instance)
    def abort(self):
        if not self.done:
            self.done=True
            if self.epoch==self.module._epoch:self.module._reserved-=len(self.specs)
    def prepare(self):
        if not self.valid():raise RuntimeError('drop reservation is no longer active')
        if not self.entities:
            m=self.module;now=m.clock()
            entities=tuple(ItemEntity(m.server.next_entity_id(),self.instance,stack,pos,velocity,
                now,self.delay,self.lifetime,m.physics) for stack,pos,velocity in self.specs)
            if any(not 0<e.entity_id<=0x7fffffff for e in entities):raise OverflowError('entity ID exceeds protocol bounds')
            for item in entities:item.alive=False
            self.entities=entities
        return self
    def commit(self):
        if not self.valid():raise RuntimeError('drop reservation is no longer active')
        m=self.module
        if m.auto_tick:asyncio.get_running_loop()  # fail before any authoritative change
        self.prepare();now=m.clock()
        for item in self.entities:
            item.alive=True;item.ready_at=now+self.delay;item.expires_at=now+self.lifetime
            item.last_physics=now;item.merge_at=now+.5;item.retry_at=item.ready_at
            m._items[item.entity_id]=item;m._index(item);m._activate(item);m._mark_merge_near(item)
        m._reserved-=len(self.specs);self.done=True;self.committed=True
        m._scene_version+=1
        m._watch();m._wake.set();m._ensure_worker()
        return self.entities
    async def publish(self):
        if self.committed:await self.module.refresh(instance=self.instance)
    def __enter__(self):return self
    def __exit__(self,*args):self.abort()


class ItemEntitiesModule(EntityReplication):
    def __init__(self,inventory,*,max_items=1024,max_visible=256,physics=True,
                 auto_tick=True,lifetime=300.,physics_budget=128,work_ms=4.,
                 write_timeout=.25,clock=time.monotonic):
        if type(max_items) is not int or not 0<=max_items<=4096:raise ValueError('max_items must be 0..4096')
        if type(max_visible) is not int or not 1<=max_visible<=4096:raise ValueError('max_visible must be 1..4096')
        if type(physics_budget) is not int or not 1<=physics_budget<=4096:raise ValueError('physics_budget must be 1..4096')
        if not all(math.isfinite(v) and v>0 for v in (lifetime,work_ms,write_timeout)):raise ValueError('positive finite timing values required')
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.max_items=max_items;self.max_visible=max_visible
        self.physics,self.auto_tick=bool(physics),bool(auto_tick)
        self.lifetime,self.physics_budget,self.work_ms=lifetime,physics_budget,work_ms
        self.write_timeout,self.clock=write_timeout,clock
        self._items={};self._cells={};self._moving=[];self._cursor=0;self._viewers={};self._watchers=[]
        self._reserved=0;self._epoch=0;self._active=False;self.server=None
        self._collecting=set();self._pending_inventory={};self.worker_error=None
        self._worker=None;self._timer=None;self._wake=asyncio.Event();self._last_sync=0.
        self._physics=None;self._data=None
        self._scene_version=0

    def setup(self,context):
        provider=self.inventory._context
        if self._active or provider is None or provider._closed or provider.server is not context.server:
            raise ValueError('install the inventory provider on this server first')
        if getattr(self.inventory,'_item_service',None) is not None:raise ValueError('inventory already has an item service')
        self._data=json.loads((Path(__file__).parents[1]/'data/item_entities.json').read_text(encoding='utf-8'))
        if self.physics:
            from ..world.item_physics import ItemPhysics
            self._physics=ItemPhysics(self._data['width'],self._data['height'])
        self.server=context.server;self._context=context;self._active=True;self._epoch+=1
        self.inventory._item_service=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(provider.add_async_cleanup(context.aclose))
        context.on(ItemDropEvent,self.on_drop)
        context.on(PlayerLeaveEvent,self.on_leave)
        context.on(PlayerWorldResetEvent,self.on_world_reset)

    @property
    def items(self):return tuple(self._items.values())
    @property
    def reserved_count(self):return self._reserved

    def _clear(self):
        if getattr(self.inventory,'_item_service',None) is self:self.inventory._item_service=None
        self._active=False;self.server=None;self._unwatch()

    def _watch(self):
        if self._active and self._items and not self._watchers:
            for kind,callback in ((PlayerJoinEvent,self.on_view),(PlayerViewEvent,self.on_view),
                (PlayerPositionEvent,self.on_position),(InventoryChangeEvent,self.on_inventory),
                (BlocksChangedEvent,self.on_blocks)):
                self._watchers.append(self.server.events.on(kind,callback))
        elif not self._items:self._unwatch()

    def _unwatch(self):
        for remove in self._watchers:remove()
        self._watchers.clear()

    def reserve(self,instance,drops,*,pickup_delay=.5,lifetime=None,allow_outside_height=False,speed_limit=2.):
        if not self._active:raise RuntimeError('item module is not installed')
        if self.server.instances.get(instance.name) is not instance:raise ValueError('instance does not belong to this server')
        lifetime=self.lifetime if lifetime is None else lifetime
        if not math.isfinite(pickup_delay) or pickup_delay<0 or not math.isfinite(lifetime) or lifetime<=0:raise ValueError('invalid item deadlines')
        if not 0<speed_limit<=4:raise ValueError('item speed limit must be in (0, 4]')
        specs=[];stacks=self.inventory.data.item_stacks
        for count,(stack,position,velocity) in enumerate(drops,1):
            if count>128:raise ValueError('drop batch is limited to 128 entities')
            if (not isinstance(stack,ItemStack) or type(stack.item_id) is not int or not 0<stack.item_id<len(stacks)
                or type(stack.count) is not int or not 0<stack.count<=stacks[stack.item_id]):raise ValueError('invalid canonical stack')
            if not self.inventory.data.valid_item(stack):raise ValueError('invalid item components')
            if len(position)!=3 or not all(math.isfinite(v) for v in position):raise ValueError('finite item position required')
            x,y,z=position;e=instance.encoder
            height_ok=abs(y)<30000000 if allow_outside_height else e.min_y-64<=y<e.min_y+e.height+64
            if not (abs(x)<30000000 and abs(z)<30000000 and height_ok):raise ValueError('item position outside bounds')
            if len(velocity)!=3 or not all(math.isfinite(v) and abs(v)<=speed_limit for v in velocity):raise ValueError('item velocity exceeds speed limit')
            specs.append((stack,tuple(position),tuple(velocity)))
        if not specs:raise ValueError('drop batch is empty')
        if len(self._items)+self._reserved+len(specs)>self.max_items:raise MemoryError('item entity limit reached')
        self._reserved+=len(specs)
        return DropBatch(self,instance,tuple(specs),pickup_delay,lifetime)

    async def spawn(self,instance,stack,position,velocity=(0.,0.,0.),*,pickup_delay=.5,lifetime=None):
        with self.reserve(instance,((stack,position,velocity),),pickup_delay=pickup_delay,lifetime=lifetime) as batch:
            item=batch.commit()[0];await batch.publish();return item

    def _gateway_eligible(self,item):
        return (self._active and item.alive and not item.picking and self.clock()<item.expires_at
                and self._items.get(item.entity_id) is item)

    @staticmethod
    def _gateway_size(item):
        return .25,.25

    def _gateway_move(self,item,point):
        item.retry_at=max(item.ready_at,self.clock())
        self._relocate(item,point,item.velocity)
        for viewer in self._viewers.values():
            seen=viewer.seen.get(item.entity_id)
            if seen is not None:seen.force_sync=True

    def _index(self,item):
        key=(item.instance,math.floor(item.x)//4,math.floor(item.y)//4,math.floor(item.z)//4)
        if key!=item.key:
            self._unindex(item);self._cells.setdefault(key,set()).add(item.entity_id);item.key=key
        if (contact:=getattr(self,'_redstone_contact',None)) is not None:contact(item)
        self._notify_hopper(item)
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:
            return gateways.notice(self,item,item.x,item.y,item.z,.25,.25)

    def _notify_hopper(self,item):
        if (contact:=getattr(self,'_cart_contact',None)) is not None:
            contact(item)
        if (hoppers:=getattr(self.inventory,'_hopper_service',None)) is not None:
            hoppers.item_changed(item)

    def _unindex(self,item):
        if item.key is not None:
            ids=self._cells.get(item.key)
            if ids is not None:
                ids.discard(item.entity_id)
                if not ids:self._cells.pop(item.key,None)
            item.key=None

    def _near(self,instance,x,y,z):
        cx,cy,cz=math.floor(x)//4,math.floor(y)//4,math.floor(z)//4
        for bx in range(cx-1,cx+2):
            for by in range(cy-1,cy+2):
                for bz in range(cz-1,cz+2):
                    for entity_id in tuple(self._cells.get((instance,bx,by,bz),())):
                        item=self._items.get(entity_id)
                        if item is not None:yield item

    def _local_drops(self,instance,position,radius):
        """Yield live drops synchronously, visiting at most the local cell volume."""
        if not self._items:return
        x,y,z=position
        xs=range(math.floor(x-radius)//4,math.floor(x+radius)//4+1)
        ys=range(math.floor(y-radius)//4,math.floor(y+radius)//4+1)
        zs=range(math.floor(z-radius)//4,math.floor(z+radius)//4+1)
        if len(self._cells)<len(xs)*len(ys)*len(zs):
            groups=(ids for (world,a,b,c),ids in self._cells.items()
                    if world is instance and a in xs and b in ys and c in zs)
        else:
            groups=(self._cells.get((instance,a,b,c),()) for a in xs for b in ys for c in zs)
        now=self.clock()
        for ids in groups:
            for identity in ids:
                item=self._items[identity]
                if item.picking or not item.ready_at<=now<item.expires_at:continue
                distance=math.dist(position,item.position)
                if distance<=radius:yield item,distance

    def _activate(self,item):
        if self.physics and item.alive and not item.resting and item.moving_slot<0:
            item.moving_slot=len(self._moving);self._moving.append(item.entity_id)

    def _deactivate(self,item):
        slot=item.moving_slot
        if slot<0:return
        last=self._moving.pop();item.moving_slot=-1
        if slot<len(self._moving):
            self._moving[slot]=last
            self._items[last].moving_slot=slot
        if not self._moving:self._cursor=0

    def _mark_merge_near(self,item):
        now=self.clock()
        for other in self._near(item.instance,item.x,item.y,item.z):
            if other.stack.same_item(item.stack) and abs(other.x-item.x)<=1 and abs(other.z-item.z)<=1 and abs(other.y-item.y)<=1:
                if not other.merge_pending:other.merge_at=now+.5
                other.merge_pending=True

    def _retire(self,item):
        if not item.alive:return
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:gateways.forget(item)
        self._deactivate(item)
        item.alive=False;self._items.pop(item.entity_id,None);self._unindex(item)
        self._scene_version+=1
        self._watch();self._wake.set()

    async def remove(self,item):
        if self._items.get(item.entity_id) is not item:return False
        self._retire(item);await self.refresh(instance=item.instance);return True

    def _carry(self, item, collector_id):
        if (not self._active or item.picking or self._items.get(item.entity_id) is not item
                or not item.ready_at <= self.clock() < item.expires_at):
            return None
        cargo = _CarriedDrop(self, item)
        item.serial += 1
        item.taken_by = collector_id
        item.taken_count = item.stack.count
        self._retire(item)
        self._reserved += 1
        return cargo

    def _automation_take(self,item,remaining):
        # The hopper commits its storage in the same event-loop turn.
        if not self._active or item.picking or self._items.get(item.entity_id) is not item:
            return False
        if remaining is None:
            self._retire(item)
        else:
            item._stack=remaining;self._scene_version+=1;self._mark_merge_near(item)
        return True

    async def teleport(self,item,position,velocity=(0.,0.,0.)):
        if self._items.get(item.entity_id) is not item:return False
        if len(position)!=3 or not all(math.isfinite(v) for v in position):raise ValueError('finite position required')
        x,y,z=position;e=item.instance.encoder
        if not (abs(x)<30000000 and abs(z)<30000000 and e.min_y-64<=y<e.min_y+e.height+64):raise ValueError('item position outside bounds')
        if len(velocity)!=3 or not all(math.isfinite(v) and abs(v)<=2 for v in velocity):raise ValueError('invalid item velocity')
        self._relocate(item,position,velocity)
        await self.refresh(instance=item.instance);return True

    def push(self,item,delta):
        """Commit a bounded additive impulse. Publish with refresh()."""
        if len(delta)!=3 or not all(math.isfinite(v) and abs(v)<=4 for v in delta):raise ValueError('invalid item impulse')
        if self._items.get(item.entity_id) is not item or item.picking:return False
        velocity=tuple(max(-4.,min(4.,a+b)) for a,b in zip(item.velocity,delta))
        self._relocate(item,item.position,velocity)
        return True

    def _relocate(self,item,position,velocity):
        item.x,item.y,item.z=position;item.vx,item.vy,item.vz=velocity
        item.on_ground=False;item.resting=not self.physics;item.last_physics=self.clock()
        self._index(item);self._activate(item);self._mark_merge_near(item);self._wake.set()
        self._scene_version+=1

    def _live(self,player):
        return (player.connection.play_joined and not player.connection.closing and
                self.inventory.inventories.get(player) is not None)



    def _metadata(self,item,stack):
        keys,types=self._data['metadata_keys'],self._data['metadata_types']
        return EntityMetadata(item.entity_id,((keys['item'],types['item_stack'],stack),
            (keys['no_gravity'],types['boolean'],not self.physics)))





    def _pickup_near(self,player,item):
        if not self._eligible(player,item) or not player.can_interact or player.game_mode==3:return False
        x,y,z=player.position
        return abs(item.x-x)<=1.3 and abs(item.z-z)<=1.3 and y-1<=item.y<=y+1.8

    async def pickup(self,player,item):
        now=self.clock()
        viewer=self._viewers.get(player)
        if (item.picking or not item.alive or now<item.ready_at or not self._pickup_near(player,item)
            or viewer is None or item.entity_id not in viewer.seen):return False
        inv=self.inventory.inventories[player];before=snapshot(inv);old_stack=item.stack
        plan=copy_inventory(inv)
        targets=self.inventory.pickup_targets(inv,old_stack) if hasattr(self.inventory,'pickup_targets') else range(9,45)
        remaining=plan._merge(old_stack,targets,self.inventory.data)
        count=old_stack.count-(remaining.count if remaining else 0)
        if not count:return False
        item.picking=True
        try:
            if self.server.events.has(ItemPickupEvent):
                event=await self.server.events.emit(ItemPickupEvent(player,item,count))
                if event.cancelled:return False
            if (not self._active or not item.alive or self._items.get(item.entity_id) is not item or
                item.stack!=old_stack or self.inventory.inventories.get(player) is not inv or
                snapshot(inv)!=before or not self._pickup_near(player,item)):return False
            inv.slots[:]=plan.slots;inv.bump()
            self._pending_inventory[player]=inv.state
            item.serial+=1;item.taken_by=player.entity_id;item.taken_count=count
            if remaining is None:self._retire(item)
            else:
                item._stack=remaining;self._scene_version+=1;self._mark_merge_near(item)
            award_stat(player,'picked_up',old_stack.item_id,count)
            await self.refresh(instance=item.instance)
            await self._refresh_inventory(player)
            return True
        finally:
            item.picking=False
            if item.alive:
                self._mark_merge_near(item)
                self._notify_hopper(item)

    async def _refresh_inventory(self,player):
        inv=self.inventory.inventories.get(player)
        sent_state=inv.state if inv is not None else None
        try:await self.inventory.refresh_inventory(player)
        except (ConnectionError,asyncio.TimeoutError):await player.connection.close()
        if self._pending_inventory.get(player)==sent_state or not self._live(player):
            self._pending_inventory.pop(player,None)

    async def _pickup_player(self,player):
        if not self._live(player) or player in self._collecting:return
        self._collecting.add(player)
        try:
            for item in tuple(self._near(player.instance,*player.position)):
                if self._pickup_near(player,item):await self.pickup(player,item)
        finally:
            self._collecting.discard(player);self._wake.set()

    def _merge(self,item,now):
        item.merge_pending=False
        if item.picking or not item.alive:return
        cap=self.inventory.data.item_stacks[item.stack.item_id]
        if item.stack.count>=cap:return
        for other in tuple(self._near(item.instance,item.x,item.y,item.z)):
            if (other.entity_id<=item.entity_id or other.picking or not other.stack.same_item(item.stack) or
                abs(other.x-item.x)>.75 or abs(other.z-item.z)>.75 or abs(other.y-item.y)>.25):continue
            n=min(cap-item.stack.count,other.stack.count)
            item._stack=item.stack.with_count(item.stack.count+n)
            self._scene_version+=1
            item.ready_at=max(item.ready_at,other.ready_at);item.expires_at=max(item.expires_at,other.expires_at)
            if n==other.stack.count:self._retire(other)
            else:
                other._stack=other.stack.with_count(other.stack.count-n)
                self._notify_hopper(other)
            self._notify_hopper(item)
            if item.stack.count==cap:break

    async def tick(self):
        if not self._active:return
        now=self.clock();cache={};started=time.perf_counter();changed=False
        for _ in range(min(len(self._moving),self.physics_budget)):
            if (time.perf_counter()-started)*1000>=self.work_ms*.5:break
            if not self._moving:break
            self._cursor%=len(self._moving)
            entity_id=self._moving[self._cursor];self._cursor+=1
            item=self._items[entity_id]
            steps=min(4,int((now-item.last_physics+.0000001)/.05))
            if steps:
                changed=True
                item.last_physics=now
                for _ in range(steps):
                    pos,vel,ground,rest=self._physics.move(item.instance,item.position,item.velocity,cache)
                    item.x,item.y,item.z=pos;item.vx,item.vy,item.vz=vel
                    item.on_ground,item.resting=ground,rest
                    entered=self._index(item);self._mark_merge_near(item)
                    if rest or entered:break
            if item.resting:self._deactivate(item)
        if changed:self._scene_version+=1
        gateways=getattr(self.server,'_gateway_contacts',None)
        if gateways is not None and gateways._pending:
            if await gateways.flush(self):self._last_sync=-math.inf
            if not self._active:return
        for item in tuple(self._items.values()):
            if now>=item.expires_at or item.y<item.instance.encoder.min_y-64:self._retire(item)
        started=time.perf_counter()
        for item in tuple(self._items.values()):
            if (time.perf_counter()-started)*1000>=self.work_ms*.25:break
            if item.merge_pending and now>=item.merge_at:self._merge(item,now)
        if now-self._last_sync>=.1 or not self._items:
            await self.refresh();self._last_sync=now
        started=time.perf_counter();attempted=0
        for item in tuple(self._items.values()):
            if attempted>=self.physics_budget or (time.perf_counter()-started)*1000>=self.work_ms*.25:break
            if now<item.ready_at or now<item.retry_at:continue
            attempted+=1
            players=[p for p in tuple(item.instance.players) if self._pickup_near(p,item)]
            item.retry_at=now+.5 if players else math.inf
            for player in players:
                if await self.pickup(player,item):break

    def _next_delay(self):
        now=self.clock();delay=.05 if self._moving else self.lifetime
        for item in self._items.values():
            delay=min(delay,item.expires_at-now)
            if item.merge_pending:delay=min(delay,item.merge_at-now)
            if item.ready_at>now:delay=min(delay,item.ready_at-now)
            elif math.isfinite(item.retry_at):delay=min(delay,item.retry_at-now)
        return max(.01,delay)

    def _ensure_worker(self):
        if self._active and self.auto_tick and self._items and (self._worker is None or self._worker.done()):
            self._worker=asyncio.create_task(self._run(),name='item-entities')

    async def _run(self):
        current=asyncio.current_task()
        try:
            while self._active and self._items:
                await self.tick()
                if not self._active or not self._items:break
                self._wake.clear()
                timer=self._timer=asyncio.get_running_loop().call_later(self._next_delay(),self._wake.set)
                try:await self._wake.wait()
                finally:timer.cancel();self._timer=None
        except Exception as exc:
            from ..log import get_logger
            self.worker_error=str(exc);self.auto_tick=False
            get_logger('items').exception('Item worker stopped; entities retained for inspection')
        finally:
            if self._worker is current:self._worker=None
            if self._active and self._items and self.auto_tick:self._ensure_worker()

    async def close(self):
        self._active=False;self._epoch+=1;self._reserved=0;self._wake.set();self._unwatch()
        worker=self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
        for item in tuple(self._items.values()):self._retire(item)
        await self.refresh()
        for player in tuple(self._pending_inventory):await self._refresh_inventory(player)
        self._viewers.clear();self._moving.clear();self._cells.clear()
        self._collecting.clear()

    async def on_drop(self,event):
        if (event.cancelled or event.batch is not None or not self._active or
            self.inventory.inventories.get(event.player) is not event.inventory or not self._live(event.player)):return
        x,y,z=event.player.position;yaw,pitch=map(math.radians,event.player.rotation)
        eye=1.27 if event.inventory.sneaking and not event.inventory.flying else 1.62
        velocity=(-math.sin(yaw)*math.cos(pitch)*.3,-math.sin(pitch)*.3+.1,math.cos(yaw)*math.cos(pitch)*.3)
        origin=(x,y+eye-.3,z) if event.origin is None else event.origin
        velocity=velocity if event.velocity is None else event.velocity
        try:event.batch=self.reserve(event.instance,((stack,origin,velocity) for stack in event.stacks))
        except (MemoryError,ValueError):event.cancelled=True

    async def on_view(self,event):
        await self._refresh_viewer(event.player);await self._pickup_player(event.player)
    async def on_position(self,event):
        viewer=self._viewers.get(event.player)
        if viewer is None or len(viewer.seen)>=self.max_visible:await self._refresh_viewer(event.player)
        await self._pickup_player(event.player)
    async def on_inventory(self,event):await self._pickup_player(event.player)
    async def on_leave(self,event):
        viewer=self._viewers.pop(event.player,None)
        if viewer is not None:viewer.seen.clear()
        self._pending_inventory.pop(event.player,None)
    async def on_world_reset(self,event):
        viewer=self._viewers.get(event.player)
        if viewer is not None:
            async with viewer.lock:
                viewer.seen.clear()
                if self._viewers.get(event.player) is viewer:self._viewers.pop(event.player,None)
    def on_blocks(self,event):
        if not self.physics:return
        for (x,y,z),old,new in event.changes:
            for item in self._near(event.instance,x,y,z):
                if abs(item.x-x)<=2 and abs(item.z-z)<=2 and abs(item.y-y)<=2:
                    item.resting=False;self._activate(item)
        self._wake.set()
