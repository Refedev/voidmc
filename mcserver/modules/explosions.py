"""Opt-in bounded Java 26.1 explosions for hostile mobs and applications."""
import asyncio
from dataclasses import dataclass
import heapq
from itertools import chain
import math
import random
import time

from ..events import BlocksChangedEvent, ExplosionEvent
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..player import Player
from ..protocol.packets.effects import Explosion
from ..world.blast import BlastScene, affected, blast_data, exposure, impact
from ..world.experience import f32
from ..world.loot import block_loot, UnsupportedLoot
from .block_interaction import broadcast_changes
from .damage_sources import scaled_mob_damage
from .entities import LivingEntity
from .player_impulse import PlayerImpulse


@dataclass(frozen=True, slots=True)
class ExplosionResult:
    affected_positions: int
    destroyed_blocks: int


class ExplosionsModule:
    """Blast rays, exposure, damage, terrain commit and personalized packets."""
    def __init__(self, vitals, *, entities=None, items=None, max_pending=2, max_blocks=2048,
                 max_targets=64, work_ms=2., can_destroy=None, rng=None):
        for name,value,limit in (('max_pending',max_pending,8), ('max_blocks',max_blocks,2048),
                                 ('max_targets',max_targets,256)):
            if type(value) is not int or not 1 <= value <= limit:
                raise ValueError(name+' outside limits')
        if not math.isfinite(work_ms) or not .25 <= work_ms <= 20.:
            raise ValueError('work_ms must be .25..20')
        if can_destroy is not None and not callable(can_destroy):
            raise TypeError('can_destroy must be a synchronous block predicate')
        self.vitals,self.entities,self.items = vitals,entities,items
        self.max_pending,self.max_blocks,self.max_targets = max_pending,max_blocks,max_targets
        self.work_seconds,self.can_destroy = work_ms/1000,can_destroy
        self.rng = random.Random() if rng is None else rng
        self._active = False
        self._context = self.server = None
        self._pending = 0

    def setup(self, context):
        providers = tuple(provider for provider in (self.vitals,self.entities,self.items) if provider is not None)
        if self._context is not None or any(not p._active or p.server is not context.server for p in providers):
            raise ValueError('install matching vitals, living and item providers first')
        if getattr(context.server, '_explosions', None) is not None:
            raise ValueError('explosion provider already installed')
        self.data = blast_data()[0]
        self.shapes = interaction_data()
        self._loot = block_loot() if self.items is not None else None
        self._particle_cloud = tuple(tuple(row) for row in self.data['cloud'])
        self._active,self._context,self.server = True,context,context.server
        self.server._explosions = self
        context.add_cleanup(self._clear)
        for provider in providers:
            context.add_cleanup(provider._context.add_async_cleanup(context.aclose))

    def _clear(self):
        self._active = False
        if getattr(self.server,'_explosions',None) is self:
            del self.server._explosions

    def _world(self, world):
        return self._active and not self._context._closed and self.server.instances.get(world.name) is world

    def _protect(self, world, position, state):
        if self.can_destroy is not None and not self.can_destroy(world, position, state):
            return True
        block = self.shapes.block(state)
        # These blocks need a dedicated explosion reaction or paired edits.
        tnt = getattr(self.server,'_tnt',None)
        if ((block.name == 'tnt' and (tnt is None or not tnt._active)) or block.name.endswith(('_door','_bed'))
                or block.has('half') and block.name in ('tall_grass','large_fern','sunflower','lilac','rose_bush','peony')):
            return True
        # Use the registered storage owners to protect stateful contents.
        return any(provider.block_entity_at(world,position) is not None
                   for provider,_ in getattr(self.server,'_block_entity_sources',()))

    def _targets(self, world, center, diameter, direct):
        actors = () if self.entities is None else self.entities._entities.values()
        tnt = getattr(self.server,'_tnt',None)
        charges = () if tnt is None or not tnt._active else tnt._items.values()
        def nearby():
            for actor in chain(world.players, actors, charges):
                if actor is direct or actor.instance is not world:
                    continue
                if isinstance(actor,Player):
                    if not actor.connection.play_joined or actor.connection.closing or actor.game_mode==3:
                        continue
                elif actor.dead:
                    continue
                point = actor.position
                distance = math.dist(point,center)
                if distance <= diameter:
                    yield distance,actor.entity_id,actor,point
        return heapq.nsmallest(self.max_targets,nearby())

    def _geometry(self, actor):
        if getattr(actor,'is_primed_tnt',False):
            return actor._owner.width,actor._owner.height,0.
        if isinstance(actor,Player):
            motion = getattr(self.server,'_player_motion',None)
            state = motion._states.get(actor) if motion is not None else None
            pose = state.pose if state is not None else 'standing'
            width,height = motion.data['poses'][pose] if motion is not None else (.6,1.8)
            eye = 1.27 if pose=='crouching' else .4 if pose=='swimming' else 1.62
        else:
            width,height = actor.width,actor.height
            eye = actor.kind.eye_height or height*.85
            if actor.kind.name=='creeper':
                eye = self.data['dimensions'][2]
        return f32(width), f32(height), f32(eye)

    async def _prepare_hits(self, scene, center, radius, direct):
        rows = []
        deadline = time.perf_counter()+self.work_seconds
        for _,_,actor,point in self._targets(scene.world,center,radius*2,direct):
            if time.perf_counter() >= deadline:
                await asyncio.sleep(0)
                if not scene.valid() or not self._world(scene.world):
                    return None
                deadline = time.perf_counter()+self.work_seconds
            width,height,eye = self._geometry(actor)
            # Larger application-created hitboxes keep exposure inside the budget.
            r,h = min(width/2,2.),min(height,4.)
            x,y,z = point
            seen = await exposure(scene,self.shapes,center,(x-r,y,z-r,x+r,y+h,z+r),work_seconds=self.work_seconds)
            if seen is None:
                return None
            hit = impact(center,radius,point,eye,seen)
            if hit is not None:
                rows.append((actor,point,actor.movement_epoch if isinstance(actor,Player) else None,hit))
        return rows

    async def _drop_batch(self, scene, blocks, radius, policy):
        world = scene.world
        enabled,decays = policy
        if self._loot is None or not blocks or not enabled:
            return None
        decay = radius if decays else None
        deadline = time.perf_counter()+self.work_seconds
        specs,latest = [],{}
        for pos,state in blocks.items():
            if time.perf_counter()>=deadline:
                await asyncio.sleep(0)
                if not scene.valid() or not self._world(world):
                    return None
                deadline = time.perf_counter()+self.work_seconds
            if self.shapes.block(state).name=='tnt':
                continue
            try:
                stacks = self._loot.roll(state,None,pos,scene.read,self.rng,explosion_radius=decay)
            except UnsupportedLoot:
                continue
            for stack in stacks:
                key = stack.item_id,stack.components
                index = latest.get(key)
                remaining = stack.count
                # Vanilla explosion drop collectors combine identical drops up to 16.
                maximum = min(16,self.items.inventory.data.item_stacks[stack.item_id])
                if index is not None:
                    old,position,velocity = specs[index]
                    added = min(remaining,maximum-old.count)
                    if added:
                        specs[index] = old.with_count(old.count+added),position,velocity
                        remaining -= added
                while remaining:
                    if len(specs)>=self.items.max_items:
                        raise MemoryError('explosion loot budget reached')
                    count = min(maximum,remaining)
                    latest[key] = len(specs)
                    point = tuple(axis+.5 for axis in pos)
                    specs.append((stack.with_count(count),point,(0.,.1,0.)))
                    remaining -= count
        if not specs:
            return None
        batch = self.items.reserve(world,specs)
        try:
            return batch.prepare()
        except BaseException:
            batch.abort()
            raise

    async def _hurt(self, world, source, direct, rows, impulses):
        for actor,point,epoch,(amount,vector) in rows:
            if not self._world(world):
                break
            attacker = source if source is not None and self.vitals._valid_attacker(source,world) else None
            kind = 'minecraft:player_explosion' if attacker is not None else 'minecraft:explosion'
            def valid():
                return (self._world(world) and actor.instance is world and actor.position==point
                        and (direct is None or self.vitals._valid_attacker(direct,world)))
            if not valid():
                continue
            if getattr(actor,'is_primed_tnt',False):
                actor._owner.push(actor,vector)
            elif isinstance(actor,Player):
                difficulty = self.vitals.difficulty
                # Both native explosion damage types scale with difficulty.
                await self.vitals.damage(actor,scaled_mob_damage(amount,difficulty),damage_type=kind,
                    attacker=attacker,direct=direct,guard=lambda:valid() and actor.movement_epoch==epoch
                    and self.vitals.difficulty==difficulty)
                if not valid() or actor.movement_epoch!=epoch or actor.game_mode==3:
                    continue
                motion = getattr(self.server,'_player_motion',None)
                state = motion._ensure(actor) if motion is not None and motion.vitals is self.vitals else None
                if actor.game_mode==1 and state is not None and state.flying:
                    continue
                if state is not None and self.vitals.can_act(actor) and any(vector):
                    value = tuple(a+b for a,b in zip(state.velocity,vector))
                    impulse = PlayerImpulse(motion,actor,state,value,owner=False)
                    if not impulse.commit():
                        continue
                    await impulse.publish()
                impulses[actor] = vector,epoch
            elif self.entities.contains(actor) and not actor.dead:
                if await self.entities.damage(actor,amount,attacker=attacker,direct=direct,damage_type=kind,guard=valid):
                    if valid() and not actor.dead:
                        motion = self.entities._motion
                        if motion is not None and motion.tracked(actor) and any(vector):
                            motion.push(actor,vector)

    async def _publish(self, world, center, radius, count, destroys, impulses):
        particle = self.data['particles'][radius>=2 and destroys]
        peers = tuple(p for p in world.players if p.instance is world and p.connection.play_joined
                      and not p.connection.closing and math.dist(p.position,center)<64.)
        shared = Explosion(center,radius,count,None,particle,self.data['sound_holder'],self._particle_cloud)
        async def send(player):
            if not self._world(world) or player.instance is not world:
                return
            hit = impulses.get(player)
            packet = shared if hit is None or player.movement_epoch!=hit[1] else Explosion(
                center,radius,count,hit[0],particle,self.data['sound_holder'],self._particle_cloud)
            await self.vitals._send(player,packet)
        for start in range(0,len(peers),16):
            await asyncio.gather(*(send(player) for player in peers[start:start+16]))

    async def explode(self, world, center, radius=3., *, source=None, direct=None, destroy_blocks=True, on_commit=None):
        """Commit one explosion. Return None for a vetoed or stale proposal."""
        center,radius = tuple(center),f32(radius)
        if (len(center)!=3 or not all(math.isfinite(v) and abs(v)<30000000 for v in center)
                or not .01 <= radius <= 6 or type(destroy_blocks) is not bool):
            raise ValueError('finite position and radius .01..6 required')
        if not self._world(world):
            raise ValueError('current instance required')
        if source is not None and (not isinstance(source,(Player,LivingEntity))
                                   or not self.vitals._valid_attacker(source,world)):
            raise ValueError('active explosion owner required')
        if direct is None:
            direct = source
        explosive = getattr(direct,'is_primed_tnt',False)
        if direct is not source and (not explosive or not self.vitals._valid_attacker(direct,world)):
            raise ValueError('active primed TNT direct source required')
        if self._pending >= self.max_pending:
            raise MemoryError('pending explosion limit reached')
        self._pending += 1
        detach = None
        drops = chain_batch = None
        try:
            if on_commit is not None and not callable(on_commit):
                raise TypeError('on_commit must be synchronous')
            mob_blast = isinstance(source,LivingEntity) and not explosive
            destroys = destroy_blocks and (not mob_blast or world_game_rule(world,'mob_griefing',True))
            def valid():
                return (self._world(world) and (direct is None or self.vitals._valid_attacker(direct,world))
                        and (not destroys or not mob_blast or world_game_rule(world,'mob_griefing',True))
                        and (not explosive or direct._owner.enabled(world)))
            events = self.server.events
            if events.has(ExplosionEvent):
                event = await events.emit(ExplosionEvent(world,center,radius,source,destroys,direct=direct))
                if (event.cancelled or (event.instance,event.position,event.radius,event.source,event.direct)
                        != (world,center,radius,source,direct)):
                    return None
                destroys = destroys and event.destroy_blocks is True
            if not valid():
                return None
            scene = BlastScene(world,center,radius)
            detach = self.server.observe_chunk_invalidations(scene.changed)
            prepared = await affected(scene,center,radius,self.rng,work_seconds=self.work_seconds,max_blocks=self.max_blocks)
            if prepared is None or not valid() or not scene.valid():
                return None
            count,blocks = prepared
            hits = await self._prepare_hits(scene,center,radius,direct)
            if hits is None or not valid() or not scene.valid():
                return None
            previous = {pos:state for pos,state in blocks.items() if not self._protect(world,pos,state)} if destroys else {}
            tnt = getattr(self.server,'_tnt',None)
            tnt_policy = tnt is not None and tnt.enabled(world)
            targets = tuple(pos for pos,state in previous.items() if tnt is not None and state in tnt.states)
            if targets and tnt_policy:
                available = max(0,tnt.max_items-len(tnt._items)-tnt._reserved)
                for pos in targets[available:]:
                    del previous[pos]
                chain_batch = tnt.reserve(world,targets[:available],source=source,chain=True)
            decay_rule,decay_default = ('tnt_explosion_drop_decay',False) if explosive else (
                'mob_explosion_drop_decay' if mob_blast else 'block_explosion_drop_decay', True)
            def loot_policy():
                return world_game_rule(world,'block_drops',True),world_game_rule(world,decay_rule,decay_default)
            policy = loot_policy()
            try:
                drops = await self._drop_batch(scene,previous,radius,policy)
            except MemoryError:
                previous.clear()
                if chain_batch is not None:
                    chain_batch.abort()
                    chain_batch = None
            if (any(self._protect(world,pos,state) for pos,state in previous.items()) or not valid() or not scene.valid()
                    or (previous and policy!=loot_policy()) or (drops is not None and not drops.valid())
                    or (chain_batch is not None and not chain_batch.valid())
                    or (targets and (tnt is not getattr(self.server,'_tnt',None) or tnt.enabled(world)!=tnt_policy))):
                return None
            try:
                if previous and not world._set_blocks(((*pos,0,False) for pos in previous),
                                                       previous,self.max_blocks,self.max_blocks):
                    return None
            except MemoryError:
                # A full modified-chunk store cannot consume reserved terrain loot.
                if drops is not None:
                    drops.abort()
                    drops = None
                if chain_batch is not None:
                    chain_batch.abort()
                    chain_batch = None
                previous.clear()
            if drops is not None:
                drops.commit()
            if chain_batch is not None:
                chain_batch.commit()
            detach()
            detach = None
            impulses = {}
            try:
                if on_commit is not None:
                    on_commit()
                await self._hurt(world,source,direct,hits,impulses)
            finally:
                try:
                    if previous and self.server.instances.get(world.name) is world:
                        changes = dict.fromkeys(previous,0)
                        try:
                            if events.has(BlocksChangedEvent):
                                await events.emit(BlocksChangedEvent(world,tuple((p,v,0) for p,v in previous.items())))
                        finally:
                            await broadcast_changes(world,changes,previous=previous)
                finally:
                    try:
                        if drops is not None and self._world(world):
                            await drops.publish()
                    finally:
                        try:
                            if chain_batch is not None and self._world(world):
                                await chain_batch.publish()
                        finally:
                            if self._world(world):
                                await self._publish(world,center,radius,count,destroys,impulses)
            return ExplosionResult(count,len(previous))
        finally:
            if chain_batch is not None:
                chain_batch.abort()
            if drops is not None:
                drops.abort()
            if detach is not None:
                detach()
            self._pending -= 1
