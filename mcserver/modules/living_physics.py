"""Explicitly tracked living entities; lazy, bounded 1-to-1 vanilla motion, pushing & cramming worker."""
import asyncio
from collections import deque
from dataclasses import dataclass
import math
import time

from ..events import BlocksChangedEvent, EntityDeathEvent, PlayerJoinEvent, PlayerPositionEvent
from ..gamerules import world_game_rule
from ..world.landing import landing_damage
from ..world.living_physics import LivingPhysics
from ..world.physics_blocks import (
    aabb_overlaps,
    bubble_column_info,
    entity_push_vector,
    is_climbable,
    is_lava,
    is_water,
    stuck_multiplier,
)

_FALL_IMMUNE = frozenset((
    'chicken', 'cat', 'ocelot', 'iron_golem', 'snow_golem', 'blaze',
    'ghast', 'happy_ghast', 'bee', 'parrot', 'bat', 'phantom', 'allay',
    'vex', 'breeze', 'slime', 'magma_cube', 'frog', 'wither', 'ender_dragon',
))

_UNPUSHABLE = frozenset(('ender_dragon', 'shulker'))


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


def _clamp_vel(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
    return (max(-4.0, min(4.0, vx)), max(-4.0, min(4.0, vy)), max(-4.0, min(4.0, vz)))


class LivingPhysicsModule:
    """Attach with track(entity). Untracked living entities remain stationary.

    Zero-idle-task 20 Hz simulation for gravity, collision, step-up, fluids,
    bidirectional player<->mob and mob<->mob pushing, cramming, and mob fall damage.
    """

    def __init__(self, entities, *, max_entities=256, max_steps=64, work_ms=8., auto_tick=True, interval=.05, clock=time.monotonic):
        if type(max_entities) is not int or not 1 <= max_entities <= 4096:
            raise ValueError('max_entities must be 1..4096')
        if type(max_steps) is not int or not 1 <= max_steps <= 512:
            raise ValueError('max_steps must be 1..512')
        if not math.isfinite(interval) or not .01 <= interval <= 1:
            raise ValueError('interval must be .01..1')
        if not math.isfinite(work_ms) or not .1 <= work_ms <= 50:
            raise ValueError('work_ms must be .1..50')
        self.entities = entities
        self.max_entities = max_entities
        self.max_steps = max_steps
        self.auto_tick = bool(auto_tick)
        self.interval = interval
        self.clock = clock
        self.work_ms = work_ms
        self._bodies = {}
        self._queue = deque()
        self._worker = None
        self._stepping = False
        self._active = False
        self._context = None
        self.worker_error = None
        self._drivers = {}
        self._player_pushed: set[tuple[int, int]] = set()
        self._world_cache: dict[tuple[object, int, int, int], int] = {}
        self._world_revs: dict[object, int] = {}

    def setup(self, context):
        parent = self.entities._context
        if self._active or not self.entities._active or parent is None or parent.server is not context.server:
            raise ValueError('install the living entity provider on this server first')
        if self.entities._motion is not None:
            raise ValueError('entity provider already has a motion policy')
        self._active = True
        self._context = context
        self.entities._motion = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(PlayerJoinEvent, lambda event: self._ensure_worker())
        context.on(PlayerPositionEvent, self.on_player_position, priority=-30)
        context.on(EntityDeathEvent, lambda event: self.forget(event.entity))

    def _clear(self):
        self._active = False
        self._player_pushed.clear()
        self._world_cache.clear()
        self._world_revs.clear()
        if self.entities._motion is self:
            self.entities._motion = None

    def tracked(self, entity):
        return entity in self._bodies

    def provide_driver(self, kind, driver):
        """Attach one movement policy to a living entity kind."""
        if not self._active or kind in self._drivers:
            raise ValueError('physics already has a driver for this kind or is inactive')
        self._drivers[kind] = driver

        def remove():
            if self._drivers.get(kind) is driver:
                del self._drivers[kind]

        return remove

    def resize(self, entity, width, height):
        body = self._bodies.get(entity)
        if body is None:
            return False
        old = body.solver
        body.solver = LivingPhysics(
            width,
            height,
            gravity=old.gravity,
            friction=old.friction,
            step_height=old.step_height,
            aquatic=old.aquatic,
            slow_fall=old.slow_fall,
            max_cells=old.max_cells,
        )
        self.wake(entity)
        return True

    def track(self, entity, *, gravity=.08, friction=.6, step_height=.6, aquatic=False, slow_fall=False):
        if not self._active or not self.entities.contains(entity) or entity.dead:
            raise ValueError('active living entity required')
        if entity in self._bodies:
            return False
        if len(self._bodies) >= self.max_entities:
            raise MemoryError('living physics budget reached')
        solver = LivingPhysics(
            entity.width,
            entity.height,
            gravity=gravity,
            friction=friction,
            step_height=step_height,
            aquatic=aquatic,
            slow_fall=slow_fall,
        )
        self._bodies[entity] = _Body(solver)
        self.wake(entity)
        return True

    def forget(self, entity):
        body = self._bodies.pop(entity, None)
        if body is None:
            return False
        driver = self._drivers.get(entity.kind.name)
        if driver is not None:
            driver.forget(entity)
        if body.queued:
            self._queue.remove(entity)
        if entity.velocity != (0., 0., 0.) or entity.on_ground:
            entity._velocity = (0., 0., 0.)
            entity._on_ground = False
            entity._revision += 1
        if not self._bodies:
            self._bodies.clear()
            self._queue = deque()
            self._player_pushed.clear()
            self._world_cache.clear()
            self._world_revs.clear()
        return True

    def wake(self, entity, *, reset=False):
        body = self._bodies.get(entity)
        if not self._active or body is None or not self.entities.contains(entity) or entity.dead:
            return False
        if reset:
            body.fall_distance = 0.
            entity._velocity = (0., 0., 0.)
            entity._on_ground = False
        body.blocked = False
        if not body.queued:
            if entity.on_ground and entity.velocity == (0., 0., 0.):
                entity._on_ground = False
                entity._revision += 1
            body.queued = True
            self._queue.append(entity)
        self._ensure_worker()
        return True

    def velocity(self, entity, value):
        value = tuple(value)
        if len(value) != 3 or not all(math.isfinite(v) and abs(v) <= 4 for v in value):
            raise ValueError('velocity requires three finite values in -4..4')
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:
            return False
        entity._velocity = value
        entity._revision += 1
        self.wake(entity)
        return True

    def knockback(self, entity, direction, *, strength=.4, resistance=0.):
        direction = tuple(direction)
        if len(direction) != 2 or not all(math.isfinite(v) for v in direction):
            raise ValueError('finite horizontal direction required')
        if not math.isfinite(strength) or not 0 <= strength <= 2 or not math.isfinite(resistance) or not 0 <= resistance <= 1:
            raise ValueError('strength must be 0..2; resistance must be 0..1')
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:
            return False
        value = LivingPhysics.knockback(entity.velocity, direction, strength, entity.on_ground, resistance)
        if value == entity.velocity:
            return False
        entity._velocity = value
        entity._revision += 1
        self.wake(entity)
        return True

    def push(self, entity, delta):
        """Bounded additive impulse, including entity collision pushing and fishing pulls."""
        delta = tuple(delta)
        if len(delta) != 3 or not all(math.isfinite(v) and abs(v) <= 4 for v in delta):
            raise ValueError('finite push in -4..4 required')
        if not self.tracked(entity) or not self.entities.contains(entity) or entity.dead:
            return False
        value = tuple(a + b for a, b in zip(entity.velocity, delta))
        # Derived impulses may exceed the public setter's limit. The solver's
        # swept-cell budget still bounds collision work before any world reads.
        entity._velocity = value
        entity._revision += 1
        self.wake(entity)
        return True

    def _player_aabb(self, player) -> tuple[float, float, float, float, float, float]:
        x, y, z = player.position
        server = self._context.server if self._context is not None else None
        motion = getattr(server, '_player_motion', None) if server is not None else None
        h = 1.8
        if motion is not None:
            st = motion._states.get(player)
            if st is not None:
                if st.pose == 'crouching':
                    h = 1.5
                elif st.pose == 'swimming':
                    h = 0.6
        return (x - 0.3, y, z - 0.3, x + 0.3, y + h, z + 0.3)

    @staticmethod
    def _entity_aabb(entity) -> tuple[float, float, float, float, float, float]:
        x, y, z = entity.position
        r = entity.width * 0.5
        return (x - r, y, z - r, x + r, y + entity.height, z + r)

    def _is_ridden_by(self, player, entity) -> bool:
        server = self._context.server if self._context is not None else None
        vehicles = getattr(server, '_vehicles', None) if server is not None else None
        if vehicles is None:
            return False
        rider_entry = vehicles._riders.get(player)
        return rider_entry is not None and rider_entry[0] == 'living' and rider_entry[1] is entity

    def _on_climbable(self, entity, data, cache: dict) -> bool:
        inst = entity.instance
        enc = inst.encoder
        ex, ey, ez = entity.position
        bx, by, bz = math.floor(ex), math.floor(ey + 0.05), math.floor(ez)
        if abs(bx) >= 30_000_000 or abs(bz) >= 30_000_000 or not (enc.min_y <= by < enc.min_y + enc.height):
            return False
        key = (inst, bx, by, bz)
        st = cache.get(key)
        if st is None:
            st = inst.get_block(bx, by, bz)
            if len(cache) < 2048:
                cache[key] = st
        return is_climbable(data, st)

    def _is_pushable(self, entity, body, cache: dict) -> bool:
        if entity.dead or entity.kind.name in _UNPUSHABLE or not self.entities.contains(entity):
            return False
        server = self._context.server if self._context is not None else None
        vehicles = getattr(server, '_vehicles', None) if server is not None else None
        if vehicles is not None and vehicles._living_riders.get(entity):
            return False
        return not self._on_climbable(entity, body.solver.data, cache)

    def on_player_position(self, event: PlayerPositionEvent) -> None:
        """Push overlapping living animals/mobs along Vanilla Entity.push(Entity) when player moves."""
        if not self._active:
            return
        player = event.player
        if player.game_mode == 3 or not player.can_interact:
            return
        vitals = self._context.server.service('vitals')
        if vitals is not None and vitals._active and not vitals.can_act(player):
            return
        inst = player.instance
        if inst is None:
            return
        pbox = self._player_aabb(player)
        px, _, pz = player.position
        motion = getattr(self._context.server, '_player_motion', None)
        known = motion.known_movement(player) if motion is not None and motion._active else (0.0, 0.0, 0.0)
        fallback = (known[0], known[2])
        if math.hypot(*fallback) < 1e-6:
            yr = math.radians(player.rotation[0])
            fallback = (-math.sin(yr), math.cos(yr))

        cx0 = math.floor(pbox[0] - 2.0) // 16
        cx1 = math.floor(pbox[3] + 2.0) // 16
        cz0 = math.floor(pbox[2] - 2.0) // 16
        cz1 = math.floor(pbox[5] + 2.0) // 16
        cache = {}
        for cx in range(cx0, cx1 + 1):
            for cz in range(cz0, cz1 + 1):
                ids = self.entities._cells.get((inst, cx, cz))
                if not ids:
                    continue
                for eid in tuple(ids):
                    entity = self.entities._entities.get(eid)
                    if entity is None:
                        continue
                    body = self._bodies.get(entity)
                    if body is None:
                        continue
                    if not aabb_overlaps(pbox, self._entity_aabb(entity)):
                        continue
                    if self._is_ridden_by(player, entity) or not self._is_pushable(entity, body, cache):
                        continue
                    dx, dz = entity_push_vector(px, pz, entity.position[0], entity.position[2], fallback=fallback)
                    if dx == 0.0 and dz == 0.0:
                        continue
                    # Cap resulting push impulse cleanly within [-4, 4]
                    nvx, nvy, nvz = _clamp_vel(entity.velocity[0] + dx, entity.velocity[1], entity.velocity[2] + dz)
                    entity._velocity = (nvx, nvy, nvz)
                    entity._revision += 1
                    self._player_pushed.add((player.entity_id, eid))
                    self.wake(entity)

    def _apply_entity_pushing(self, entity, body, cache: dict, pushed_pairs: set, cramming_hits: list) -> None:
        """Apply Vanilla mob<->player & mob<->mob separation and maxEntityCramming checks."""
        if not self._is_pushable(entity, body, cache):
            return
        inst = entity.instance
        ex, _, ez = entity.position
        ebox = self._entity_aabb(entity)
        overlaps = 0

        for player in inst.players:
            if player.game_mode == 3 or player.connection.closing or not player.connection.play_joined:
                continue
            if self._is_ridden_by(player, entity):
                continue
            if not aabb_overlaps(self._player_aabb(player), ebox):
                continue
            overlaps += 1
            if (player.entity_id, entity.entity_id) in self._player_pushed:
                continue
            dx, dz = entity_push_vector(player.position[0], player.position[2], ex, ez)
            if dx != 0.0 or dz != 0.0:
                entity._velocity = _clamp_vel(entity.velocity[0] + dx, entity.velocity[1], entity.velocity[2] + dz)
                entity._revision += 1

        cx0 = math.floor(ebox[0] - 2.0) // 16
        cx1 = math.floor(ebox[3] + 2.0) // 16
        cz0 = math.floor(ebox[2] - 2.0) // 16
        cz1 = math.floor(ebox[5] + 2.0) // 16
        for cx in range(cx0, cx1 + 1):
            for cz in range(cz0, cz1 + 1):
                ids = self.entities._cells.get((inst, cx, cz))
                if not ids:
                    continue
                for other_id in tuple(ids):
                    other = self.entities._entities.get(other_id)
                    if other is None or other is entity or other.dead:
                        continue
                    obody = self._bodies.get(other)
                    if obody is None or not aabb_overlaps(ebox, self._entity_aabb(other)):
                        continue
                    if not self._is_pushable(other, obody, cache):
                        continue
                    overlaps += 1
                    pair = (entity.entity_id, other_id) if entity.entity_id < other_id else (other_id, entity.entity_id)
                    if pair in pushed_pairs:
                        continue
                    pushed_pairs.add(pair)
                    dx, dz = entity_push_vector(ex, ez, other.position[0], other.position[2], fallback=(0.01, 0.0))
                    if dx != 0.0 or dz != 0.0:
                        entity._velocity = _clamp_vel(entity.velocity[0] - dx, entity.velocity[1], entity.velocity[2] - dz)
                        entity._revision += 1
                        other._velocity = _clamp_vel(other.velocity[0] + dx, other.velocity[1], other.velocity[2] + dz)
                        other._revision += 1
                        self.wake(other)

        if overlaps > 0:
            cram_limit = world_game_rule(inst, 'max_entity_cramming', 24)
            if type(cram_limit) is int and cram_limit > 0 and overlaps >= cram_limit:
                cramming_hits.append((entity, 6.0))

    def on_blocks(self, event):
        for entity in tuple(self._bodies):
            if entity.instance is not event.instance:
                continue
            x, y, z = entity.position
            r = entity.width / 2 + 1
            if any(abs(pos[0] + .5 - x) <= r and y - 2 <= pos[1] <= y + entity.height + 1 and abs(pos[2] + .5 - z) <= r
                   for pos, *_ in event.changes):
                self.wake(entity)

    def _update_body(self, entity, point, velocity, grounded, cache=None):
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
            cactus.notify_entity_moved(entity, cache=cache)
        hazards = getattr(self.entities, '_hazards_service', None)
        if hazards is not None:
            hazards.notify_entity_moved(entity, cache=cache)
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

        data = body.solver.data
        state_fn = body.solver.state
        bx = math.floor(point[0])
        by = math.floor(point[1] + 0.05)
        bz = math.floor(point[2])
        at_state = state_fn(entity.instance, bx, by, bz, cache)
        in_water = is_water(data, at_state)
        in_lava = is_lava(data, at_state)
        climbable = is_climbable(data, at_state)
        stuck = stuck_multiplier(data, at_state)
        bubble = bubble_column_info(entity.instance, bx, by, bz, data, state_fn, cache) if in_water else None

        if (
            in_water
            or climbable
            or stuck is not None
            or bubble is not None
            or body.solver.gravity <= 0.05
            or body.solver.slow_fall
        ):
            body.fall_distance = 0.0
        elif in_lava:
            body.fall_distance *= 0.5
        elif not grounded and point[1] < old_y and velocity[1] >= -0.06 and body.solver._adjacent_honey(entity.instance, point, entity.width * 0.5, cache):
            body.fall_distance = 0.0
        elif point[1] < old_y:
            body.fall_distance += old_y - point[1]

        if grounded:
            if (
                body.fall_distance > 0.0
                and entity.kind.name not in _FALL_IMMUNE
                and world_game_rule(entity.instance, 'fall_damage', True)
            ):
                below_st = state_fn(entity.instance, bx, math.floor(point[1] - 0.2), bz, cache)
                if not below_st:
                    below_st = state_fn(entity.instance, bx, math.floor(point[1] - 0.500001), bz, cache)
                dmg, dmg_kind = landing_damage(data, below_st, body.fall_distance, 3.0, 1.0)
                if dmg > 0:
                    fall_hits.append((entity, float(dmg), dmg_kind))
            body.fall_distance = 0.0

        if self._update_body(entity, point, velocity, grounded, cache=cache):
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
        # Reuse revision-validated block reads across ticks for real Instances (bounded <= 4096);
        # mock worlds without _edit_revision stay tick-local only.
        for inst in tuple(self._world_revs):
            rev = getattr(inst, '_edit_revision', None)
            if rev is None or self._world_revs[inst] != rev or (
                self._context is not None and self._context.server.instances.get(getattr(inst, 'name', None)) is not inst
            ):
                self._world_revs.pop(inst, None)
                self._world_cache = {k: v for k, v in self._world_cache.items() if k[0] is not inst}
        if len(self._world_cache) > 8192:
            self._world_cache.clear()
            self._world_revs.clear()
        cache = dict(self._world_cache)
        processed = 0
        started = time.perf_counter()
        fall_hits = []
        cramming_hits = []
        pushed_pairs = set()
        try:
            count = min(self.max_steps, len(self._queue))
            workers = getattr(self._context.server, 'workers', None) if self._context is not None else None
            use_pool = (
                count >= 16
                and workers is not None
                and workers.physics_enabled
                and workers.layout.chunk_backend == 'threads-nogil'
            )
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
                        self._apply_entity_pushing(entity, body, cache, pushed_pairs, cramming_hits)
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
                        self._apply_entity_pushing(entity, body, cache, pushed_pairs, cramming_hits)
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
            # Persist revision-tracked Instance block reads up to budget; discard mock world entries.
            if len(cache) <= 8192:
                kept = {}
                revs = {}
                for k, v in cache.items():
                    inst_obj = k[0]
                    rev = getattr(inst_obj, '_edit_revision', None)
                    if rev is not None:
                        kept[k] = v
                        revs[inst_obj] = rev
                self._world_cache = kept
                self._world_revs = revs
            cache.clear()
            for ent, dmg, dmg_kind in fall_hits:
                if self._active and self.entities.contains(ent) and not ent.dead:
                    await self.entities.damage(ent, dmg, damage_type=dmg_kind)
            for ent, dmg in cramming_hits:
                if self._active and self.entities.contains(ent) and not ent.dead:
                    await self.entities.damage(ent, dmg, damage_type='minecraft:cramming')
            for world in worlds:
                if self._active:
                    await self.entities.refresh(instance=world)
            return processed
        finally:
            self._player_pushed.clear()
            self._stepping = False

    def _ensure_worker(self):
        if self._active and self.auto_tick and self.worker_error is None and self._queue and self._worker is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return  # track() may run while constructing an application
            self._worker = loop.create_task(self._run(), name='living-physics')
            self._worker.add_done_callback(self._finished)

    def _finished(self, task):
        # Also handles cancellation before the coroutine's first instruction.
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = 'CancelledError: motion worker cancelled; use resume()'

    async def _run(self):
        try:
            while self._active and self.auto_tick and self._queue:
                start = self.clock()
                await self.step()
                if self._queue:
                    await asyncio.sleep(max(0., self.interval - (self.clock() - start)))
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = 'CancelledError: motion worker cancelled; use resume()'
            raise
        except Exception as error:
            self.worker_error = f'{type(error).__name__}: {error}'
            from ..log import get_logger
            get_logger('living_physics').exception('Living physics stopped; use resume() after repair')
        finally:
            self._worker = None

    def resume(self):
        self.worker_error = None
        self._ensure_worker()

    async def close(self):
        self._clear()
        worker = self._worker
        reentrant = self.entities._sending.get(asyncio.current_task())
        if worker is not None and worker is not asyncio.current_task():
            # A writer callback may close the parent while this worker awaits
            # replication. Do not cancel/await the task awaiting that callback.
            if reentrant is None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                if self._worker is worker:
                    self._worker = None
        if reentrant is not None:
            self.entities._viewers.pop(reentrant, None)
            await reentrant.connection.close()
        worlds = {entity.instance for entity in self._bodies}
        for entity in tuple(self._bodies):
            self.forget(entity)
        self._queue.clear()
        for world in worlds:
            if self.entities._active:
                await self.entities.refresh(instance=world)
