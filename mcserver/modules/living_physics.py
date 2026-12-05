"""Explicitly tracked terrestrial entities; one lazy, bounded motion worker."""
import asyncio
from collections import deque
from dataclasses import dataclass
import math
import time

from ..events import BlocksChangedEvent,PlayerJoinEvent,EntityDeathEvent
from ..gamerules import world_game_rule
from ..world.living_physics import LivingPhysics

_FALL_IMMUNE = frozenset((
    'chicken', 'cat', 'ocelot', 'iron_golem', 'snow_golem', 'blaze',
    'ghast', 'happy_ghast', 'bee', 'parrot', 'bat', 'phantom', 'allay',
    'vex', 'breeze', 'slime', 'magma_cube', 'frog', 'wither', 'ender_dragon',
))


@dataclass(slots=True)
class _Body:
    solver: object
    queued: bool = False
    blocked: bool = False
    fall_distance: float = 0.0


class _SnapshotMiss(Exception):
    pass


class _SnapshotWorld:
    """Read-only swept-AABB block snapshot safe to query from physics worker threads."""

    __slots__ = ('encoder', 'blocks', 'server')

    def __init__(self, encoder, blocks: dict[tuple[int, int, int], int]) -> None:
        self.encoder = encoder
        self.blocks = blocks
        self.server = None

    def get_block(self, x: int, y: int, z: int) -> int:
        value = self.blocks.get((x, y, z))
        if value is None:
            raise _SnapshotMiss()
        return value


def _solve_physics_batch(items: list[tuple]) -> list[tuple | None]:
    """Run pure collision calculations against immutable block snapshots off the loop."""
    results: list[tuple | None] = []
    for solver, snap, position, velocity, on_ground in items:
        local_cache: dict = {}
        try:
            res = solver.move(snap, position, velocity, local_cache, on_ground=on_ground)
        except _SnapshotMiss:
            res = None
        results.append(res)
    return results


class LivingPhysicsModule:
    """Attach with track(entity). Untracked living entities remain stationary.

    Max_steps bounds bodies per turn, not a hard time budget. Network refresh
    is batched once per changed instance. Sleeping bodies have no timer. Raw
    storage edits require wake(entity); committed gameplay edits wake nearby
    bodies automatically. No fluids, step-up, mob AI or natural spawning here.
    """
    def __init__(self,entities,*,max_entities=256,max_steps=32,work_ms=3.,auto_tick=True,interval=.05,clock=time.monotonic):
        if type(max_entities) is not int or not 1<=max_entities<=4096:raise ValueError('max_entities must be 1..4096')
        if type(max_steps) is not int or not 1<=max_steps<=256:raise ValueError('max_steps must be 1..256')
        if not math.isfinite(interval) or not .01<=interval<=1:raise ValueError('interval must be .01..1')
        if not math.isfinite(work_ms) or not .1<=work_ms<=50:raise ValueError('work_ms must be .1..50')
        self.entities=entities;self.max_entities=max_entities;self.max_steps=max_steps
        self.auto_tick=bool(auto_tick);self.interval=interval;self.clock=clock
        self.work_ms=work_ms
        self._bodies={};self._queue=deque();self._worker=None;self._stepping=False
        self._active=False;self._context=None;self.worker_error=None
        self._drivers={}

    def setup(self,context):
        parent=self.entities._context
        if self._active or not self.entities._active or parent is None or parent.server is not context.server:
            raise ValueError('install the living entity provider on this server first')
        if self.entities._motion is not None:raise ValueError('entity provider already has a motion policy')
        self._active=True;self._context=context;self.entities._motion=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(BlocksChangedEvent,self.on_blocks)
        context.on(PlayerJoinEvent,lambda event:self._ensure_worker())
        context.on(EntityDeathEvent,lambda event:self.forget(event.entity))

    def _clear(self):
        self._active=False
        if self.entities._motion is self:self.entities._motion=None

    def tracked(self,entity):return entity in self._bodies

    def provide_driver(self, kind, driver):
        """Attach one movement policy to a living entity kind."""
        if not self._active or kind in self._drivers:
            raise ValueError('physics already has a driver for this kind or is inactive')
        self._drivers[kind] = driver

        def remove():
            if self._drivers.get(kind) is driver:
                del self._drivers[kind]

        return remove

    def resize(self,entity,width,height):
        body=self._bodies.get(entity)
        if body is None:return False
        old=body.solver
        body.solver=LivingPhysics(width,height,gravity=old.gravity,friction=old.friction,max_cells=old.max_cells)
        self.wake(entity)
        return True

    def track(self,entity,*,gravity=.08,friction=.6):
        if not self._active or not self.entities.contains(entity) or entity.dead:raise ValueError('active living entity required')
        if entity in self._bodies:return False
        if len(self._bodies)>=self.max_entities:raise MemoryError('living physics budget reached')
        solver=LivingPhysics(entity.width,entity.height,gravity=gravity,friction=friction)
        self._bodies[entity]=_Body(solver);self.wake(entity);return True

    def forget(self,entity):
        body=self._bodies.pop(entity,None)
        if body is None:return False
        driver=self._drivers.get(entity.kind.name)
        if driver is not None:driver.forget(entity)
        if body.queued:
            self._queue.remove(entity)
        if entity.velocity!=(0.,0.,0.) or entity.on_ground:
            entity._velocity=(0.,0.,0.);entity._on_ground=False;entity._revision+=1
        if not self._bodies:
            self._bodies.clear();self._queue=deque()
        return True

    def wake(self,entity,*,reset=False):
        body=self._bodies.get(entity)
        if not self._active or body is None or not self.entities.contains(entity) or entity.dead:return False
        if reset:entity._velocity=(0.,0.,0.);entity._on_ground=False
        body.blocked=False
        if not body.queued:
            if entity.on_ground and entity.velocity==(0.,0.,0.):
                entity._on_ground=False;entity._revision+=1
            body.queued=True;self._queue.append(entity)
        self._ensure_worker();return True

    def velocity(self,entity,value):
        value=tuple(value)
        if len(value)!=3 or not all(math.isfinite(v) and abs(v)<=4 for v in value):raise ValueError('velocity requires three finite values in -4..4')
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:return False
        entity._velocity=value;entity._revision+=1;self.wake(entity);return True

    def knockback(self,entity,direction,*,strength=.4,resistance=0.):
        direction=tuple(direction)
        if len(direction)!=2 or not all(math.isfinite(v) for v in direction):raise ValueError('finite horizontal direction required')
        if not math.isfinite(strength) or not 0<=strength<=2 or not math.isfinite(resistance) or not 0<=resistance<=1:
            raise ValueError('strength must be 0..2; resistance must be 0..1')
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:return False
        value=LivingPhysics.knockback(entity.velocity,direction,strength,entity.on_ground,resistance)
        if value==entity.velocity:return False
        entity._velocity=value;entity._revision+=1;self.wake(entity);return True

    def push(self,entity,delta):
        """Bounded additive impulse, including projectile and fishing pulls."""
        delta=tuple(delta)
        if len(delta)!=3 or not all(math.isfinite(v) and abs(v)<=4 for v in delta):raise ValueError('finite push in -4..4 required')
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:return False
        value=tuple(a+b for a,b in zip(entity.velocity,delta))
        # Derived impulses may exceed the public setter's limit. The solver's
        # swept-cell budget still bounds collision work before any world reads.
        entity._velocity=value;entity._revision+=1;self.wake(entity);return True

    def on_blocks(self,event):
        for entity in tuple(self._bodies):
            if entity.instance is not event.instance:continue
            x,y,z=entity.position;r=entity.width/2+1
            if any(abs(pos[0]+.5-x)<=r and y-2<=pos[1]<=y+entity.height+1 and abs(pos[2]+.5-z)<=r
                   for pos,*_ in event.changes):self.wake(entity)

    def _update_body(self, entity, point, velocity, grounded):
        if (point, velocity, grounded) == (entity.position, entity.velocity, entity.on_ground):
            return False
        old_cell = self.entities._cell(entity)
        entity._position, entity._velocity, entity._on_ground = point, velocity, grounded
        age = getattr(self.entities, '_age_service', None)
        if age is not None:
            age.update(entity)
        entity._revision += 1
        new_cell = self.entities._cell(entity)
        if old_cell != new_cell:
            self.entities._unindex(entity, key=old_cell)
            self.entities._index(entity, key=new_cell)
        self.entities._cell_changed(entity, old_cell, new_cell)
        cactus = getattr(self.entities, '_cactus_service', None)
        if cactus is not None:
            cactus.notify_entity_moved(entity)
        hazards = getattr(self.entities, '_hazards_service', None)
        if hazards is not None:
            hazards.notify_entity_moved(entity)
        return True

    def _piston_displace(self, entity, point, velocity, grounded):
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:
            return False
        if (point, velocity, grounded) == (entity.position, entity.velocity, entity.on_ground):
            return False
        self.wake(entity)
        return self._update_body(entity, point, velocity, grounded)

    def _commit_step(self, entity, body, old_y, point, velocity, grounded, resting, cache, worlds, fall_hits):
        body.blocked = resting and not grounded
        encoder = entity.instance.encoder
        if point[1] < encoder.min_y:
            self.entities._retire(entity)
            worlds.add(entity.instance)
            return
        if abs(point[0]) >= 30000000 or abs(point[2]) >= 30000000 or point[1] >= encoder.min_y + encoder.height:
            point = entity.position
            velocity = (0., 0., 0.)
            resting = True
            grounded = False
        at_state = body.solver.state(entity.instance, math.floor(point[0]), math.floor(point[1]), math.floor(point[2]), cache)
        in_water = body.solver.data.block(at_state).name == 'water' or body.solver.data.properties(at_state).get('waterlogged', False)
        if in_water or body.solver.gravity <= 0.05:
            body.fall_distance = 0.0
        elif point[1] < old_y:
            body.fall_distance += old_y - point[1]
        if grounded:
            if (
                body.fall_distance > 3.0
                and entity.kind.name not in _FALL_IMMUNE
                and world_game_rule(entity.instance, 'fall_damage', True)
            ):
                fall_hits.append((entity, float(math.ceil(body.fall_distance - 3.0))))
            body.fall_distance = 0.0
        if self._update_body(entity, point, velocity, grounded):
            worlds.add(entity.instance)
        if not resting:
            self.wake(entity)

    @staticmethod
    def _snapshot_body(instance, solver, position, velocity, cache):
        vel = tuple(0. if abs(v) < .003 else v for v in velocity)
        r = solver.width / 2
        box = (
            position[0] - r, position[1], position[2] - r,
            position[0] + r, position[1] + solver.height, position[2] + r,
        )
        bounds = [
            (math.floor(min(box[i], box[i] + vel[i])) - 1,
             math.floor(max(box[i + 3], box[i + 3] + vel[i])) + 1)
            for i in range(3)
        ]
        cells = math.prod(hi - lo + 1 for lo, hi in bounds)
        if cells > solver.max_cells:
            return _SnapshotWorld(instance.encoder, {})
        enc = instance.encoder
        y_lo = max(enc.min_y, bounds[1][0])
        y_hi = min(enc.min_y + enc.height - 1, bounds[1][1])
        blocks: dict[tuple[int, int, int], int] = {}
        state_fn = solver.state
        for by in range(y_lo, y_hi + 1):
            for bz in range(bounds[2][0], bounds[2][1] + 1):
                for bx in range(bounds[0][0], bounds[0][1] + 1):
                    blocks[(bx, by, bz)] = state_fn(instance, bx, by, bz, cache)
        return _SnapshotWorld(enc, blocks)

    async def step(self):
        if not self._active or self._stepping:
            return 0
        self._stepping = True
        worlds = set()
        cache = {}
        processed = 0
        started = time.perf_counter()
        fall_hits = []
        try:
            count = min(self.max_steps, len(self._queue))
            workers = getattr(self._context.server, 'workers', None) if self._context is not None else None
            use_pool = count >= 4 and workers is not None and workers.physics_enabled
            if use_pool:
                staged = []
                batch_inputs = []
                inline = []
                for _ in range(count):
                    if staged and (time.perf_counter() - started) * 1000 >= self.work_ms:
                        break
                    entity = self._queue.popleft()
                    body = self._bodies.get(entity)
                    if body is None:
                        continue
                    body.queued = False
                    if not self.entities.contains(entity) or entity.dead:
                        self.forget(entity)
                        continue
                    old_y = entity.position[1]
                    try:
                        driver = self._drivers.get(entity.kind.name)
                        if driver is not None:
                            driver.drive(entity)
                        inst = entity.instance
                        redstone = getattr(getattr(inst, 'server', None), '_redstone', None)
                        has_pistons = redstone is not None and bool(redstone.pistons.chunks)
                        if has_pistons:
                            inline.append((entity, body, old_y))
                        else:
                            snap = self._snapshot_body(inst, body.solver, entity.position, entity.velocity, cache)
                            staged.append((entity, body, inst, old_y, entity._revision))
                            batch_inputs.append((body.solver, snap, entity.position, entity.velocity, entity.on_ground))
                    except BaseException:
                        self.wake(entity)
                        raise
                if batch_inputs:
                    try:
                        solved = await workers.run_physics(_solve_physics_batch, batch_inputs)
                    except BaseException:
                        for entity, *_ in staged:
                            self.wake(entity)
                        for entity, *_ in inline:
                            self.wake(entity)
                        raise
                    if not self._active:
                        cache.clear()
                        return processed
                    for (entity, body, inst, old_y, rev), result in zip(staged, solved):
                        if self._bodies.get(entity) is not body or not self.entities.contains(entity) or entity.dead:
                            continue
                        if entity.instance is not inst or entity._revision != rev:
                            self.wake(entity)
                            continue
                        if result is None:
                            try:
                                result = body.solver.move(inst, entity.position, entity.velocity, cache, on_ground=entity.on_ground)
                            except BaseException:
                                self.wake(entity)
                                raise
                        point, velocity, grounded, resting = result
                        processed += 1
                        self._commit_step(entity, body, old_y, point, velocity, grounded, resting, cache, worlds, fall_hits)
                for entity, body, old_y in inline:
                    if self._bodies.get(entity) is not body or not self.entities.contains(entity) or entity.dead:
                        continue
                    try:
                        point, velocity, grounded, resting = body.solver.move(
                            entity.instance, entity.position, entity.velocity, cache, on_ground=entity.on_ground
                        )
                    except BaseException:
                        self.wake(entity)
                        raise
                    processed += 1
                    self._commit_step(entity, body, old_y, point, velocity, grounded, resting, cache, worlds, fall_hits)
            else:
                for _ in range(count):
                    if processed and (time.perf_counter() - started) * 1000 >= self.work_ms:
                        break
                    entity = self._queue.popleft()
                    body = self._bodies.get(entity)
                    if body is None:
                        continue
                    body.queued = False
                    if not self.entities.contains(entity) or entity.dead:
                        self.forget(entity)
                        continue
                    old_y = entity.position[1]
                    try:
                        driver = self._drivers.get(entity.kind.name)
                        if driver is not None:
                            driver.drive(entity)
                        point, velocity, grounded, resting = body.solver.move(
                            entity.instance, entity.position, entity.velocity, cache, on_ground=entity.on_ground
                        )
                    except BaseException:
                        # The source may fail before a motion commit. Keep this
                        # body reachable by resume(), not stranded off the queue.
                        self.wake(entity)
                        raise
                    processed += 1
                    self._commit_step(entity, body, old_y, point, velocity, grounded, resting, cache, worlds, fall_hits)
            # Scratch collision states must not live across network callbacks.
            cache.clear()
            for ent, dmg in fall_hits:
                if self._active and self.entities.contains(ent) and not ent.dead:
                    await self.entities.damage(ent, dmg, damage_type='minecraft:fall')
            for world in worlds:
                if self._active:
                    await self.entities.refresh(instance=world)
            return processed
        finally:
            self._stepping = False

    def _ensure_worker(self):
        if self._active and self.auto_tick and self.worker_error is None and self._queue and self._worker is None:
            try:loop=asyncio.get_running_loop()
            except RuntimeError:return # track() may run while constructing an application
            self._worker=loop.create_task(self._run(),name='living-physics')
            self._worker.add_done_callback(self._finished)

    def _finished(self,task):
        # Also handles cancellation before the coroutine's first instruction.
        if self._worker is task:
            self._worker=None
            if task.cancelled() and self._active:
                self.worker_error='CancelledError: motion worker cancelled; use resume()'

    async def _run(self):
        try:
            while self._active and self.auto_tick and self._queue:
                start=self.clock();await self.step()
                if self._queue:await asyncio.sleep(max(0.,self.interval-(self.clock()-start)))
        except asyncio.CancelledError:
            if self._active:self.worker_error='CancelledError: motion worker cancelled; use resume()'
            raise
        except Exception as error:
            self.worker_error=f'{type(error).__name__}: {error}'
            from ..log import get_logger
            get_logger('living_physics').exception('Living physics stopped; use resume() after repair')
        finally:self._worker=None

    def resume(self):
        self.worker_error=None;self._ensure_worker()

    async def close(self):
        self._clear();worker=self._worker
        reentrant=self.entities._sending.get(asyncio.current_task())
        if worker is not None and worker is not asyncio.current_task():
            # A writer callback may close the parent while this worker awaits
            # replication. Do not cancel/await the task awaiting that callback.
            if reentrant is None:
                worker.cancel();await asyncio.gather(worker,return_exceptions=True)
                if self._worker is worker:self._worker=None
        if reentrant is not None:
            self.entities._viewers.pop(reentrant,None)
            await reentrant.connection.close()
        worlds={entity.instance for entity in self._bodies}
        for entity in tuple(self._bodies):self.forget(entity)
        self._queue.clear()
        for world in worlds:
            if self.entities._active:await self.entities.refresh(instance=world)
