"""Opt-in creeper pursuit, reversible fuse and charged explosions."""
import asyncio
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
import math
import random
import time

from ..events import (EntityDeathEvent, PlayerJoinEvent, PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent,
                      PlayerWorldResetEvent, PlayerVitalsEvent)
from ..game_data import game_data
from ..protocol.packets.gameplay import ItemStack
from ..log import get_logger
from ..protocol.packets.effects import NamedSound
from ..world.block_ray import BlockRay
from ..world.durability import damage_stack
from ..world.experience import f32
from ..world.navigation import GroundSearch
from .block_rules import _Context, PlanRejected
from .item_damage import publish_equipment_damage
from .living_loot import LivingLootModule


_ACTION = ContextVar('creeper_tick',default=None)


@dataclass(slots=True)
class Fuse:
    direction: int = -1
    elapsed: int = 0
    ignited: bool = False
    charged: bool = False

    def aim(self, squared_distance, visible):
        if self.ignited:
            self.direction = 1
        elif (self.direction>0 or squared_distance<9) and squared_distance<=49 and visible:
            self.direction = 1
        else:
            self.direction = -1

    def advance(self, limit):
        if self.ignited:
            self.direction = 1
        primed = self.direction>0 and self.elapsed==0
        self.elapsed = max(0,min(limit,self.elapsed+self.direction))
        return primed,self.elapsed==limit


@dataclass(slots=True)
class _Brain:
    fuse: Fuse = field(default_factory=Fuse)
    target: object = None
    search: GroundSearch | None = None
    path: tuple = ()
    index: int = 0
    cell: tuple = ()
    replan_at: int = 0
    escape: tuple | None = None


class CreeperModule:
    """Track individual creepers over the shared physics and blast providers."""
    def __init__(self, motion, explosions, *, max_entities=32, max_brains=32,
                 max_nodes=128, work_ms=3., auto_tick=True, rng=None):
        for name,value,low,high in (('max_entities',max_entities,1,256),('max_brains',max_brains,1,64),
                                    ('max_nodes',max_nodes,8,512)):
            if type(value) is not int or not low<=value<=high:
                raise ValueError(name+' outside limits')
        if not math.isfinite(work_ms) or not .25<=work_ms<=20.:
            raise ValueError('work_ms must be .25..20')
        self.motion,self.explosions = motion,explosions
        self.entities,self.vitals = motion.entities,explosions.vitals
        self.max_entities,self.max_brains,self.max_nodes = max_entities,max_brains,max_nodes
        self.work_seconds,self.auto_tick = work_ms/1000,bool(auto_tick)
        self.rng = random.Random() if rng is None else rng
        self._brains,self._order = {},deque()
        self._active = self._ticking = False
        self._context = self._worker = None
        self.worker_error = None
        self._tick = 0
        self._charged_killer = None
        self._charged_head_dropped = False

    def setup(self, context):
        if (self._context is not None or not self.motion._active or self.motion._context.server is not context.server
                or not self.explosions._active or self.explosions.server is not context.server
                or self.explosions.entities is not self.entities):
            raise ValueError('install matching motion and explosions first')
        self.data = self.explosions.data
        self.max_health,self.speed,self.follow_range,self.gravity,self.step_height,self.jump = self.data['attributes']
        self.eye_height = f32(self.data['dimensions'][2])
        self._rays = BlockRay()
        self._unbreaking = context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        swell,charged,ignited = self.data['keys']
        self._poses = tuple(((swell,1,direction),(charged,8,power),(ignited,8,lit))
                            for lit in (False,True) for power in (False,True) for direction in (-1,1))
        self._remove_driver = self.motion.provide_driver('creeper', self)
        context.add_cleanup(self._remove_driver)
        self._remove_metadata = self.entities.observe_equipment(
            'creeper',self._empty_equipment,metadata=self._metadata,defaults=self._poses[0])
        context.add_cleanup(self._remove_metadata)
        self._active,self._context = True,context
        self.entities._creepers = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        for parent in (self.motion._context,self.explosions._context):
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        for kind in (PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,PlayerViewEvent,PlayerWorldResetEvent,PlayerVitalsEvent):
            context.on(kind,self._on_player)
        context.on(EntityDeathEvent,self._on_entity_death,priority=15)

    def _clear(self):
        self._active = False
        self._remove_driver()
        self._remove_metadata()
        if getattr(self.entities,'_creepers',None) is self:
            del self.entities._creepers

    def track(self, actor):
        if not self._active or not self.entities.contains(actor) or actor.dead or actor.kind.name!='creeper':
            raise ValueError('active creeper required')
        if actor in self._brains:
            return False
        if len(self._brains)>=self.max_entities:
            raise MemoryError('creeper brain budget reached')
        self.motion.track(actor,gravity=self.gravity)
        self._brains[actor] = _Brain()
        self._order.append(actor)
        self._ensure_worker()
        return True

    def forget(self, actor):
        if self._brains.pop(actor,None) is None:
            return False
        self._order.remove(actor)
        return True

    @staticmethod
    def _empty_equipment(actor):
        return ()

    def _metadata(self, actor):
        brain = self._brains.get(actor)
        if brain is None or actor.dead:
            return self._poses[0]
        fuse = brain.fuse
        return self._poses[(fuse.direction>0)+2*fuse.charged+4*fuse.ignited]

    def _ignite(self, actor, *, repeat=False):
        brain = self._brains.get(actor)
        if (not self._active or brain is None or actor.dead or self.vitals.difficulty==0
                or brain.fuse.ignited and not repeat):
            return False
        brain.fuse.ignited = True
        brain.fuse.direction = 1
        self._ensure_worker()
        return True

    async def ignite(self, actor):
        if not self._ignite(actor):
            return False
        await self.entities.refresh(instance=actor.instance)
        return True

    async def use_igniter(self, inventory, player, inv, actor, item, hand):
        if item is None or actor not in self._brains or not self._active:
            return False
        action = next((name for name in self.data['igniters'] if inventory.data.item_id(name)==item.item_id),None)
        if action is None:
            return False
        slot = 45 if hand else 36+inv.selected
        if inv.slots[slot]!=item or self.vitals.difficulty==0:
            return False
        charge = action=='minecraft:fire_charge'
        after = item
        if charge:
            after = item.with_count(item.count-1) if item.count>1 else None
        elif player.game_mode!=1:
            after = damage_stack(item,1,inventory.data.item_info(item.item_id)[0],self._unbreaking,self.rng)
        if not self._ignite(actor,repeat=True):
            return False
        if after != item:
            inv.slots[slot] = after
            inv.bump()
        name = 'minecraft:item.firecharge.use' if charge else 'minecraft:item.flintandsteel.use'
        pitch = f32(f32(self.rng.randrange(1 << 24)/(1 << 24)*f32(.4))+f32(.8))
        sound = NamedSound(name,self.data['prime_sound'][1],actor.position,1.,pitch)
        try:
            if after is None and not charge:
                await publish_equipment_damage(inventory,player,((slot,True,48 if hand else 47),))
            elif after!=item:
                await inventory.refresh_inventory(player)
        finally:
            try:
                if self._active:
                    await self.entities.refresh(instance=actor.instance)
            finally:
                if self._active and self.entities.contains(actor):
                    await self.entities._publish(actor,(sound,),exclude=player)
        return True

    async def charge(self, actor):
        brain = self._brains.get(actor)
        if not self._active or brain is None or actor.dead or brain.fuse.charged:
            return False
        brain.fuse.charged = True
        await self.entities.refresh(instance=actor.instance)
        return True

    def _eligible(self, actor, player):
        return (self._active and self.vitals.difficulty!=0 and self.entities.contains(actor) and not actor.dead
            and player.instance is actor.instance and player.game_mode in (0,2) and player.can_interact
            and self.vitals.can_act(player) and math.dist(actor.position,player.position)<=self.follow_range
            and self.entities.visible_to(player,actor))

    def _visible(self, actor, player):
        x,y,z = actor.position
        px,py,pz = player.position
        origin = x,y+self.eye_height,z
        delta = px-x,py+self.explosions._geometry(player)[2]-origin[1],pz-z
        length = math.hypot(*delta)
        if length < 1e-8:
            return True
        try:
            hit = self._rays._ray(_Context(actor.instance),origin,tuple(axis/length for axis in delta),
                                  length,False,player.has_chunk)
        except PlanRejected:
            return False
        return hit is None or hit[0]>=length-1e-7

    def _select(self, actor, brain):
        if brain.target is not None and self._eligible(actor,brain.target):
            return brain.target,self._visible(actor,brain.target)
        brain.target,brain.search,brain.path,brain.cell = None,None,(),()
        nearest = math.inf
        for player in actor.instance.players:
            if not self._eligible(actor,player):
                continue
            distance = math.dist(actor.position,player.position)
            if distance<nearest and self._visible(actor,player):
                brain.target,nearest = player,distance
        return brain.target,brain.target is not None

    def _plan(self, actor, brain, player, deadline):
        if brain.fuse.direction>0 or player is None:
            brain.search,brain.path,brain.cell = None,(),()
            return
        cell = tuple(math.floor(value) for value in player.position)
        if brain.search is None and (cell!=brain.cell or self._tick>=brain.replan_at):
            brain.search = GroundSearch(actor.instance,actor.position,player.position,actor.width,actor.height,
                                        limit=self.max_nodes)
            brain.cell,brain.replan_at = cell,self._tick+20
        if brain.search is not None:
            for _ in range(4):
                if time.perf_counter()>=deadline:
                    break
                brain.search.advance()
                if brain.search.done:
                    brain.path,brain.index = brain.search.path,0
                    brain.search = None
                    break
        if brain.index<len(brain.path):
            self.motion.wake(actor)

    def drive(self, actor):
        brain = self._brains.get(actor)
        if brain is None:
            return
        if brain.target is None or brain.fuse.direction>0 or not self._eligible(actor,brain.target):
            return
        if brain.escape is not None:
            dx, dz = brain.escape
            vx, vy, vz = actor.velocity
            actor._velocity = (max(-4., min(4., vx + dx*.14)), vy, max(-4., min(4., vz + dz*.14)))
            return
        x,y,z = actor.position
        while brain.index<len(brain.path):
            px,py,pz = brain.path[brain.index]
            dx,dy,dz = px-x,py-y,pz-z
            distance = math.hypot(dx,dz)
            if distance>.25 or abs(dy)>.55:
                break
            brain.index += 1
        else:
            return
        if distance<1e-8:
            return
        yaw = actor.rotation[0]
        turn = (math.degrees(math.atan2(-dx,dz))-yaw+180)%360-180
        rotation = yaw+max(-90.,min(90.,turn)),0.
        if actor.rotation!=rotation:
            actor._rotation = rotation
            actor._revision += 1
        solver = self.motion._bodies[actor].solver
        acceleration = self.speed*.98*(self.speed*.21600002/max(.001,solver.friction**3) if actor.on_ground else .02)
        vx,vy,vz = actor.velocity
        if actor.on_ground and dy>self.step_height and distance<1.1:
            vy = self.jump
        actor._velocity = vx+dx/distance*acceleration,vy,vz+dz/distance*acceleration

    async def _prime(self, actor):
        name,category = self.data['prime_sound']
        packet = NamedSound(name,category,actor.position,1.,.5)
        players = tuple(player for player in actor.instance.players if player.instance is actor.instance
                       and player.connection.play_joined and not player.connection.closing
                       and math.dist(player.position,actor.position)<16.)
        for start in range(0,len(players),16):
            await asyncio.gather(*(self.vitals._send(player,packet) for player in players[start:start+16]))

    async def _on_entity_death(self, event):
        if self._charged_killer is None or self._charged_head_dropped or event.attacker is not self._charged_killer:
            return
        head_name = {
            'zombie': 'zombie_head',
            'skeleton': 'skeleton_skull',
            'creeper': 'creeper_head',
            'piglin': 'piglin_head',
            'wither_skeleton': 'wither_skeleton_skull',
        }.get(event.entity.kind.name)
        items = getattr(self.explosions, 'items', None)
        if head_name is None or items is None or not items._active:
            return
        try:
            hid = game_data().item_id(head_name)
        except ValueError:
            return
        self._charged_head_dropped = True
        await items.spawn(event.entity.instance, ItemStack(hid, 1), event.entity.position, (0., .1, 0.))

    async def _detonate(self, actor, brain):
        committed = False
        def commit():
            nonlocal committed
            committed = True
        prev_killer, prev_flag = self._charged_killer, self._charged_head_dropped
        if brain.fuse.charged:
            self._charged_killer, self._charged_head_dropped = actor, False
        try:
            if self._active and self.entities.contains(actor) and not actor.dead:
                await self.explosions.explode(actor.instance,actor.position,self.data['radius']*(2 if brain.fuse.charged else 1),
                                              source=actor,on_commit=commit)
        except MemoryError:
            pass
        finally:
            self._charged_killer, self._charged_head_dropped = prev_killer, prev_flag
            if committed:
                self.entities._retire(actor)
            else:
                brain.fuse.elapsed,brain.fuse.direction,brain.fuse.ignited = 0,-1,False

    async def tick(self):
        if not self._active or self._ticking:
            return 0
        self._ticking = True
        self._tick += 1
        token = _ACTION.set(self)
        worlds = set()
        processed = 0
        deadline = time.perf_counter()+self.work_seconds
        try:
            for _ in range(min(len(self._order),self.max_brains)):
                if not self._active or not self._order or (processed and time.perf_counter()>=deadline):
                    break
                actor = self._order.popleft()
                self._order.append(actor)
                if not self.entities.contains(actor) or actor.dead or not self.motion.tracked(actor):
                    self.forget(actor)
                    continue
                processed += 1
                before,brain = self._metadata(actor),self._brains[actor]
                if self.vitals.difficulty==0:
                    brain.target,brain.fuse.direction,brain.fuse.ignited = None,-1,False
                primed,ready = brain.fuse.advance(self.data['fuse_ticks'])
                if primed:
                    await self._prime(actor)
                    if not self._active or not self.entities.contains(actor) or actor.dead:
                        continue
                if ready:
                    worlds.add(actor.instance)
                    await self._detonate(actor,brain)
                    continue
                player,visible = self._select(actor,brain)
                squared = math.inf if player is None else sum((a-b)**2 for a,b in zip(actor.position,player.position))
                brain.fuse.aim(squared,visible)
                brain.escape = None
                if player is not None and brain.fuse.direction <= 0:
                    taming = getattr(self._context.server, '_taming', None)
                    if taming is not None and taming._active:
                        brain.escape = taming.repel_vector(actor)
                if brain.escape is not None:
                    self.motion.wake(actor)
                self._plan(actor,brain,player if brain.escape is None else None,deadline)
                if before!=self._metadata(actor):
                    worlds.add(actor.instance)
            return processed
        finally:
            try:
                for world in worlds:
                    if self.entities._active:
                        await self.entities.refresh(instance=world)
            finally:
                _ACTION.reset(token)
                self._ticking = False

    def _on_player(self, event):
        if not isinstance(event,PlayerLeaveEvent):
            self._ensure_worker(event.player)

    def _has_work(self):
        return any(brain.target is not None or brain.fuse.ignited or brain.fuse.elapsed or
                   any(self._eligible(actor,p) for p in actor.instance.players) for actor,brain in self._brains.items())

    def _ensure_worker(self, player=None):
        if not (self._active and self.auto_tick and self.worker_error is None and self._worker is None):
            return
        possible = self._has_work() if player is None else any(self._eligible(actor,player) for actor in self._brains)
        if not possible:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(),name='creeper-brains')
        self._worker.add_done_callback(self._finished)

    def _finished(self, task):
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = 'CancelledError: creeper worker cancelled'

    async def _run(self):
        try:
            while self._active and self._has_work():
                start = time.perf_counter()
                await self.tick()
                if self._active and self._has_work():
                    await asyncio.sleep(max(0.,.05-(time.perf_counter()-start)))
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = 'CancelledError: creeper worker cancelled'
            raise
        except Exception as error:
            self.worker_error = f'{type(error).__name__}: {error}'
            get_logger('creepers').exception('Creeper policy stopped; use resume() after repair')
        finally:
            self._worker = None

    def resume(self):
        self.worker_error = None
        self._ensure_worker()

    async def close(self):
        self._clear()
        task = asyncio.current_task()
        reentrant = self.entities._sending.get(task)
        worker = self._worker
        if worker is not None and worker is not task and _ACTION.get() is not self and reentrant is None:
            worker.cancel()
            await asyncio.gather(worker,return_exceptions=True)
        if reentrant is not None:
            self.entities._viewers.pop(reentrant,None)
            await reentrant.connection.close()
        self._brains.clear()
        self._order.clear()
        if self.entities._active:
            await self.entities.refresh()


class CreeperLootModule(LivingLootModule):
    """Gunpowder and credited experience for a killed creeper."""
    _attribute = '_creeper_loot'

    def _eligible(self, actor):
        return actor.kind.name=='creeper'

    def _experience_value(self, actor):
        return 5

    def _roll_items(self, actor, player_kill, looting, smelt):
        count = self.rng.randrange(3)
        if looting:
            count += math.floor(f32(looting*(self.rng.randrange(1 << 24)/(1 << 24)))+.5)
        if count:
            yield 'gunpowder',count
