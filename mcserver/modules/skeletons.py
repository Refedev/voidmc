"""Optional Overworld skeleton equipment, pursuit and ranged attacks."""
import asyncio
from collections import deque
from dataclasses import dataclass, field
import math
import random
import time

from ..events import (PlayerJoinEvent, PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent,
                      PlayerWorldResetEvent, PlayerVitalsEvent)
from ..log import get_logger
from ..world.experience import f32
from ..world.navigation import GroundSearch
from ..world.skeleton import BowGoal, launch, skeleton_data
from .block_rules import BlockInteractionRules, PlanRejected, _Context
from .entity_replication import _WRITER
from .living_loot import LivingLootModule


@dataclass(slots=True)
class _Brain:
    goal: BowGoal = field(default_factory=BowGoal)
    target: object = None
    search: GroundSearch | None = None
    path: tuple = ()
    index: int = 0
    destination: tuple = ()
    replan_at: int = 0
    escape: tuple | None = None

    def reset(self):
        self.goal = BowGoal()
        self.escape = self.target = self.search = None
        self.path = self.destination = ()
        self.index = self.replan_at = 0


class SkeletonModule:
    """Track regular skeletons explicitly. An idle world has no bow-goal timer."""
    def __init__(self, motion, vitals, arrows, *, max_entities=32, max_brains=32,
                 max_nodes=128, work_ms=3., auto_tick=True, rng=None):
        for name, value, limit in (
            ('max_entities', max_entities, 256), ('max_brains', max_brains, 64),
            ('max_nodes', max_nodes, 512),
        ):
            if type(value) is not int or not (8 if name == 'max_nodes' else 1) <= value <= limit:
                raise ValueError(name + ' outside limits')
        if not math.isfinite(work_ms) or not .1 <= work_ms <= 50:
            raise ValueError('work_ms must be .1..50')
        self.motion, self.vitals, self.arrows = motion, vitals, arrows
        self.entities = motion.entities
        self.max_entities, self.max_brains, self.max_nodes = max_entities, max_brains, max_nodes
        self.work_ms, self.auto_tick = work_ms, bool(auto_tick)
        self.rng = random.Random() if rng is None else rng
        self._brains, self._order = {}, deque()
        self._worker = self._context = None
        self._tick = 0
        self._active = self._ticking = False
        self.worker_error = None

    def setup(self, context):
        if (self._context is not None or not self.motion._active or not self.arrows._active
                or self.motion._context.server is not context.server or self.arrows.server is not context.server
                or self.arrows.vitals is not self.vitals or self.arrows.entities is not self.entities):
            raise ValueError('install matching living physics, vitals and arrows first')
        self.data = skeleton_data()
        self.max_health, self.speed, self.follow_range, self.gravity, self.step_height, self.jump = self.data['attributes']
        self.eye_height = f32(self.data['dimensions'][2])
        self._kit = ((0, self.arrows.inventory.item('bow')),)
        self._arrow = self.arrows.inventory.item('arrow')
        pose, hand = self.data['keys']
        self._poses = (((pose, 0, 0), (hand, 0, 0)), ((pose, 0, 4), (hand, 0, 0)),
                       ((pose, 0, 4), (hand, 0, 1)))
        self._rules = BlockInteractionRules()
        self._remove_driver = self.motion.provide_driver('skeleton', self)
        context.add_cleanup(self._remove_driver)
        self._remove_equipment = self.entities.observe_equipment(
            'skeleton', self._equipment, metadata=self._metadata, defaults=self._poses[0])
        context.add_cleanup(self._remove_equipment)
        self._active, self._context = True, context
        self.entities._skeletons = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        for parent in (self.motion._context, self.arrows._context):
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        for event in (PlayerJoinEvent, PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent,
                      PlayerWorldResetEvent, PlayerVitalsEvent):
            context.on(event, self._on_player)

    def _clear(self):
        self._active = False
        self._remove_driver()
        self._remove_equipment()
        if getattr(self.entities, '_skeletons', None) is self:
            del self.entities._skeletons

    def track(self, entity):
        if not self._active or not self.entities.contains(entity) or entity.dead or entity.kind.name != 'skeleton':
            raise ValueError('active regular skeleton required')
        if entity in self._brains:
            return False
        if len(self._brains) >= self.max_entities:
            raise MemoryError('skeleton brain budget reached')
        self.motion.track(entity, gravity=self.gravity)
        self._brains[entity] = _Brain()
        self._order.append(entity)
        self._ensure_worker()
        return True

    def forget(self, entity):
        if self._brains.pop(entity, None) is None:
            return False
        self._order.remove(entity)
        return True

    def _equipment(self, entity):
        return self._kit

    def _metadata(self, entity):
        brain = self._brains.get(entity)
        if brain is None or brain.target is None or brain.escape is not None or entity.dead:
            return self._poses[0]
        return self._poses[1 + (brain.goal.draw_at is not None)]

    def _eligible(self, entity, player):
        return (self._active and self.vitals.difficulty != 0 and self.entities.contains(entity) and not entity.dead
                and player.instance is entity.instance and player.game_mode in (0, 2)
                and player.can_interact and self.vitals.can_act(player)
                and self.entities.visible_to(player, entity)
                and math.dist(entity.position, player.position) <= self.follow_range)

    def _player_eye(self, player):
        motion = getattr(self.entities.server, '_player_motion', None)
        state = motion._states.get(player) if motion is not None else None
        pose = state.pose if state is not None else 'standing'
        return f32(1.27 if pose == 'crouching' else .4 if pose == 'swimming' else 1.62)

    def _offset(self, entity, player):
        x, y, z = entity.position
        px, py, pz = player.position
        return px-x, py-y+self._player_eye(player)-self.eye_height, pz-z

    def _sight(self, entity, player, offset):
        length = math.hypot(*offset)
        if length < 1e-8:
            return True
        x, y, z = entity.position
        origin = x, y+self.eye_height, z
        try:
            hit = self._rules._ray(_Context(entity.instance), origin, tuple(v/length for v in offset),
                                   length, False, player.has_chunk)
        except PlanRejected:
            return False
        return hit is None or hit[0] >= length-1e-7

    def _find_target(self, entity):
        nearest = None
        distance = math.inf
        for player in entity.instance.players:
            if self._eligible(entity, player):
                squared = sum((a-b)**2 for a, b in zip(entity.position, player.position))
                if squared < distance and self._sight(entity, player, self._offset(entity, player)):
                    nearest, distance = player, squared
        return nearest

    def _aim(self, entity, offset):
        dx, dy, dz = offset
        yaw, pitch = entity.rotation
        turn = (math.degrees(math.atan2(-dx, dz)) - yaw + 180) % 360 - 180
        tilt = -math.degrees(math.atan2(dy, math.hypot(dx, dz))) - pitch
        rotation = (yaw + max(-30., min(30., turn)), pitch + max(-30., min(30., tilt)))
        if rotation == entity.rotation:
            return False
        entity._rotation = rotation
        entity._revision += 1
        return True

    def _plan(self, entity, brain, player, deadline):
        if brain.goal.strafe >= 0:
            brain.search = None
            brain.path, brain.destination = (), ()
            self.motion.wake(entity)
            return
        destination = tuple(math.floor(v) for v in player.position)
        if brain.search is None and (self._tick >= brain.replan_at or destination != brain.destination):
            brain.search = GroundSearch(entity.instance, entity.position, player.position, entity.width,
                                        entity.height, limit=self.max_nodes)
            brain.destination, brain.replan_at = destination, self._tick+20
        if brain.search is not None:
            for _ in range(4):
                if time.perf_counter() >= deadline:
                    break
                brain.search.advance()
                if brain.search.done:
                    brain.path, brain.index = brain.search.path, 0
                    brain.search = None
                    break
        if brain.index < len(brain.path):
            self.motion.wake(entity)

    def drive(self, entity):
        brain = self._brains.get(entity)
        if brain is None or brain.target is None or not self._eligible(entity, brain.target):
            return
        x, y, z = entity.position
        if brain.escape is not None:
            dx, dz = brain.escape
            dy, distance, drive_speed = 0., 1., self.speed*1.2
        elif brain.goal.strafe >= 0:
            px, _, pz = brain.target.position
            dx, dz = px-x, pz-z
            distance = math.hypot(dx, dz)
            if distance < 1e-8:
                return
            forward = -.5 if brain.goal.backwards else .5
            sideways = .5 if brain.goal.clockwise else -.5
            dx, dz = (dx*forward-dz*sideways)/distance, (dz*forward+dx*sideways)/distance
            dy, drive_speed = 0., self.speed*.25
        else:
            while brain.index < len(brain.path):
                px, py, pz = brain.path[brain.index]
                dx, dy, dz = px-x, py-y, pz-z
                distance = math.hypot(dx, dz)
                if distance > .25 or abs(dy) > .55:
                    break
                brain.index += 1
            else:
                return
            if distance < 1e-8:
                return
            dx, dz, drive_speed = dx/distance, dz/distance, self.speed
        friction = self.motion._bodies[entity].solver.friction
        force = .98 * (drive_speed*.21600002/max(.001, friction**3) if entity.on_ground else .02)
        if brain.goal.strafe < 0:
            force *= drive_speed
        vx, vy, vz = entity.velocity
        if entity.on_ground and dy > self.step_height and distance < 1.1:
            vy = self.jump
        entity._velocity = (max(-4., min(4., vx+dx*force)), vy, max(-4., min(4., vz+dz*force)))

    async def _shoot(self, entity, brain, player):
        x, y, z = entity.position
        origin = x, y+self.eye_height-f32(.1), z
        px, py, pz = player.position
        height = self.arrows._box(player)[4] - py
        dx, dz = px-x, pz-z
        direction = dx, py+height/3-origin[1]+math.hypot(dx, dz)*f32(.2), dz
        difficulty = self.vitals.difficulty
        velocity, damage = launch(direction, difficulty, self.rng)
        try:
            lease = self.arrows.reserve(entity.instance, origin, velocity, owner=entity, stack=self._arrow,
                                        base_damage=damage, pickup='disallowed')
        except MemoryError:
            return
        try:
            lease.commit()
            brain.goal.fired(self.data['ticks'][difficulty == 3])
            name, category, _ = self.data['sound']
            pitch = f32(1/f32(f32(self.rng.random()*f32(.4))+f32(.8)))
            await lease.publish()
            await self.arrows._sound(entity.instance, entity.position, pitch, name, category)
        finally:
            lease.abort()

    async def tick(self):
        """Advance one nominal 20 Hz game tick with bounded brain and path work."""
        if not self._active or self._ticking:
            return 0
        self._ticking = True
        self._tick += 1
        deadline = time.perf_counter() + self.work_ms / 1000
        processed = 0
        worlds = set()
        try:
            for _ in range(min(self.max_brains, len(self._order))):
                if not self._active or not self._order or (processed and time.perf_counter() >= deadline):
                    break
                entity = self._order.popleft()
                self._order.append(entity)
                if not self.entities.contains(entity) or entity.dead or not self.motion.tracked(entity):
                    self.forget(entity)
                    continue
                processed += 1
                brain = self._brains[entity]
                player = brain.target
                before = self._metadata(entity)
                if player is None or not self._eligible(entity, player):
                    if player is not None:
                        brain.reset()
                    player = brain.target = self._find_target(entity)
                if player is not None:
                    taming = getattr(self._context.server, '_taming', None)
                    escape = taming.repel_vector(entity) if taming is not None and taming._active else None
                    if escape is not None:
                        if brain.escape is None:
                            brain.reset()
                            brain.target = player
                        brain.escape = escape
                        self.motion.wake(entity)
                        if before != self._metadata(entity):
                            worlds.add(entity.instance)
                        continue
                    brain.escape = None
                    offset = self._offset(entity, player)
                    visible = self._sight(entity, player, offset)
                    squared = sum((a-b)**2 for a, b in zip(entity.position, player.position))
                    ready = brain.goal.advance(self._tick, visible, squared, self.rng)
                    if brain.goal.seen < -60:
                        brain.reset()
                    else:
                        self._plan(entity, brain, player, deadline)
                        if self._aim(entity, offset):
                            worlds.add(entity.instance)
                        if ready:
                            worlds.add(entity.instance)
                            await self._shoot(entity, brain, player)
                if before != self._metadata(entity):
                    worlds.add(entity.instance)
            return processed
        finally:
            try:
                for world in worlds:
                    if self._active:
                        await self.entities.refresh(instance=world)
            finally:
                self._ticking = False

    def _on_player(self, event):
        if not isinstance(event, PlayerLeaveEvent):
            self._ensure_worker(event.player)

    def _has_work(self):
        return any(brain.target is not None or any(self._eligible(entity, p) for p in entity.instance.players)
                   for entity, brain in self._brains.items())

    def _ensure_worker(self, player=None):
        if not (self._active and self.auto_tick and self.worker_error is None and self._worker is None):
            return
        possible = self._has_work() if player is None else any(self._eligible(e, player) for e in self._brains)
        if not possible:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name='skeleton-brains')
        self._worker.add_done_callback(self._finished)

    def _finished(self, task):
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = 'CancelledError: skeleton worker cancelled'

    async def _run(self):
        try:
            while self._active and self._has_work():
                start = time.perf_counter()
                await self.tick()
                if self._active and self._has_work():
                    await asyncio.sleep(max(0., .05-(time.perf_counter()-start)))
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = 'CancelledError: skeleton worker cancelled'
            raise
        except Exception as error:
            self.worker_error = f'{type(error).__name__}: {error}'
            get_logger('skeletons').exception('Skeleton policy stopped; use resume() after repair')
        finally:
            self._worker = None

    def resume(self):
        self.worker_error = None
        self._ensure_worker()

    async def close(self):
        self._clear()
        task = asyncio.current_task()
        reentrant = self.entities._sending.get(task)
        writer = _WRITER.get()
        if reentrant is None and writer is not None and writer[0] is self.arrows:
            reentrant = writer[1]
        worker = self._worker
        if worker is not None and worker is not task and reentrant is None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        if reentrant is not None:
            self.entities._viewers.pop(reentrant, None)
            await reentrant.connection.close()
        self._brains.clear()
        self._order.clear()
        if self.entities._active:
            await self.entities.refresh()


class SkeletonLootModule(LivingLootModule):
    """Bone and arrow drops, with five XP for a credited kill."""
    _attribute = '_skeleton_loot'

    def setup(self, context):
        self._loot = tuple(skeleton_data()['loot'])
        super().setup(context)

    def _eligible(self, entity):
        return entity.kind.name == 'skeleton'

    def _experience_value(self, entity):
        return 5

    def _roll_items(self, entity, player_kill, looting, smelt):
        for name in self._loot:
            count = self.rng.randrange(3)
            if looting:
                count += math.floor(f32(looting * (self.rng.randrange(1 << 24)/(1 << 24))) + .5)
            if count:
                yield name, count
