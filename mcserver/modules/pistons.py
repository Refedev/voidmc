"""Event-driven movement and temporary block entities for redstone pistons."""
from dataclasses import dataclass
from itertools import product
import random

from ..gamerules import world_game_rule
from ..protocol.packets.block_events import BlockAction
from ..protocol.packets.signs import BlockEntityData
from ..world.border import contains_block
from ..world.piston_motion import collision_shapes
from ..world.pistons import PistonState, piston_data
from .block_interaction import broadcast_block_packet, broadcast_block_sound
from .block_rules import DIRECTION, FACES, _Context, offset
from .piston_entities import PistonEntities


TASK = 10
DOWN, UP = FACES[:2]


@dataclass(frozen=True, slots=True)
class MovingBlock:
    marker: int
    state: int
    source: bool


@dataclass(slots=True)
class Motion:
    piston: PistonState
    extending: bool
    start: int
    blocks: dict
    actor_motion: bool = False
    steps: int = 0
    revision: int = 0


class PistonCircuits:
    def __init__(self, owner):
        self.owner = owner
        self.data = None
        self.phases = {}
        self.chunks = {}
        self.observed = {}
        self.entities = PistonEntities(owner)

    def setup(self):
        self.data = piston_data()
        self.moving_types = {state: state for state in self.data.moving}

    @staticmethod
    def _chunk(position):
        return position[0] >> 4, position[2] >> 4

    def check(self, world, position):
        known = self.observed.get(world)
        if known is None or position not in known:
            if sum(map(len, self.observed.values())) < self.owner.queue.capacity:
                self.observed.setdefault(world, set()).add(position)
        key = world, position, TASK
        pending = self.owner.queue.pending.get(key)
        if pending is not None and pending[0] > self.owner.clock() and (world, position) in self.phases:
            # A signal can end an extension before the motion deadline.
            self.owner.queue.discard(key)
        return self.owner._schedule(key)

    def _near(self, world, position, *, above_only=False):
        known = self.observed.get(world)
        if not known:
            return
        below = offset(position, DOWN)
        if below in known:
            self.check(world, below)
        for index, side in enumerate(FACES):
            if index != 0 and (base := offset(below, side)) in known:
                self.check(world, base)
            if not above_only and (base := offset(position, side)) in known:
                self.check(world, base)

    def signals_changed(self, world, source):
        self._near(world, source, above_only=True)

    def edited(self, world, position, old, state):
        if old in self.data.moving:
            chunk = world, self._chunk(position)
            cells = self.chunks.get(chunk)
            if cells is not None and position in cells:
                motion = cells.pop(position)
                motion.blocks.pop(position, None)
                motion.revision += 1
                if not cells:
                    del self.chunks[chunk]
        if old in self.data.bases and state not in self.data.bases:
            known = self.observed.get(world)
            if known is not None:
                known.discard(position)
                if not known:
                    del self.observed[world]
        if state in self.data.bases:
            self.check(world, position)
        self._near(world, position)

    def _powered(self, context, position, facing):
        world = context.instance
        redstone = self.owner.data
        read = context.read
        chests = self.owner._chest_counts(world)
        comparator = self.owner.diodes.reader(world)

        def signal(source, face):
            return redstone.signal_at(read, source, read(source), face,
                                      chest_count=chests, comparator_out=comparator) > 0

        if any(signal(offset(position, step), face) for face, step in enumerate(FACES) if face != facing):
            return True
        if signal(position, 0):
            return True
        above = offset(position, UP)
        return any(signal(offset(above, step), face) for face, step in enumerate(FACES) if face != 0)

    def _attach(self, world, position, motion, lease):
        self.phases[world, position] = motion
        for cell in motion.blocks:
            self.chunks.setdefault((world, self._chunk(cell)), {})[cell] = motion
        lease.commit(self._next_step(motion))

    def _deadline(self, motion):
        return self.owner._tick_origin + (motion.start + self.data.motion_ticks + 1) / 20

    def _next_step(self, motion):
        if motion.actor_motion and motion.steps < self.data.motion_ticks:
            return self.owner._tick_origin + (motion.start + motion.steps + 1) / 20
        return self._deadline(motion)

    def _forget(self, world, position, motion):
        self.phases.pop((world, position), None)
        if not self.phases:
            self.entities.deltas.clear()
        self.owner.queue.discard((world, position, TASK))
        for cell in motion.blocks:
            chunk = world, self._chunk(cell)
            cells = self.chunks.get(chunk)
            if cells is not None and cells.get(cell) is motion:
                del cells[cell]
                if not cells:
                    del self.chunks[chunk]

    def reset(self, world, chunk):
        known = self.observed.get(world)
        if known:
            if chunk is None:
                del self.observed[world]
            else:
                known.difference_update({position for position in known if self._chunk(position) == chunk})
                if not known:
                    del self.observed[world]
        for (owner, position), motion in tuple(self.phases.items()):
            if owner is not world:
                continue
            if chunk is None:
                self._forget(world, position, motion)
            else:
                for cell in tuple(motion.blocks):
                    if self._chunk(cell) == chunk:
                        motion.blocks.pop(cell)
                        motion.revision += 1
        if chunk is not None:
            self.chunks.pop((world, chunk), None)

    def connected_part(self, context, position, state):
        piston = self.data.bases.get(state)
        if piston is not None:
            if not piston.extended:
                return None
            front = offset(position, FACES[piston.facing])
            front_state = context.read(front)
            if front_state == piston.head:
                return front
            cells = self.chunks.get((context.instance, self._chunk(front)))
            motion = cells.get(front) if cells else None
            if motion is not None and motion.extending and motion.blocks[front].source:
                return front
        elif state in self.data.heads:
            facing = DIRECTION[self.data.blocks.properties(state)['facing']]
            base = offset(position, FACES[facing ^ 1])
            installed = self.data.bases.get(context.read(base))
            if installed is not None and installed.extended and installed.head == state:
                return base
        return None

    def block_entity_at(self, world, position):
        cells = self.chunks.get((world, self._chunk(position)))
        motion = cells.get(position) if cells else None
        if motion is None:
            return None
        moving = motion.blocks[position]
        if world.get_block(*position) != moving.marker:
            return None
        elapsed = self.owner._now_tick() - motion.start - 1
        progress = max(0, min(elapsed, self.data.motion_ticks)) / self.data.motion_ticks
        tag = self.data.tile_tag(moving.state, motion.piston.facing, progress, motion.extending, moving.source)
        return BlockEntityData(position, self.data.entity_type, tag)

    def chunk_block_entities(self, world, cx, cz, sections):
        moving = self.chunks.get((world, (cx, cz)))
        if not moving:
            return
        for x, y, z, marker in world.encoder.select_blocks(sections, self.moving_types):
            position = cx * 16 + x, y, cz * 16 + z
            motion = moving.get(position)
            if motion is not None and motion.blocks[position].marker == marker:
                if (row := self.block_entity_at(world, position)) is not None:
                    yield row

    def collision_boxes(self, world, bounds, piston_direction):
        now = self.owner._now_tick()
        x, y, z = bounds
        for cx, cz in product(range((x[0] - 1) >> 4, ((x[1] + 1) >> 4) + 1),
                              range((z[0] - 1) >> 4, ((z[1] + 1) >> 4) + 1)):
            for position, motion in self.chunks.get((world, (cx, cz)), {}).items():
                if not (x[0] - 1 <= position[0] <= x[1] + 1 and y[0] - 1 <= position[1] <= y[1] + 1
                        and z[0] - 1 <= position[2] <= z[1] + 1):
                    continue
                piston = motion.piston
                block = motion.blocks[position]
                elapsed = motion.steps if motion.actor_motion else min(now - motion.start, self.data.motion_ticks)
                progress = elapsed / self.data.motion_ticks
                travel = piston.facing if motion.extending else piston.facing ^ 1
                yield from collision_shapes(self.data, piston, block.state, position, block.source,
                                            motion.extending, progress, ignore_motion=piston_direction == travel)

    def _drops(self, context, broken):
        provider = self.owner.items
        if not broken or provider is None or not provider._active:
            return None
        world = context.instance
        if not world_game_rule(world, 'block_drops', True):
            return None
        from ..world.loot import UnsupportedLoot, block_loot

        rows = []
        for position, state in broken.items():
            try:
                stacks = block_loot().roll(state, None, position, context.original, random)
            except UnsupportedLoot:
                continue
            center = tuple(coordinate + .5 for coordinate in position)
            rows.extend((stack, center, (0., .1, 0.)) for stack in stacks)
        return provider.reserve(world, rows) if rows else None

    async def _effect(self, world, position, motion, action):
        piston = motion.piston
        base_state = piston.toggled if motion.extending else piston.moving
        packet = BlockAction(position, action, piston.facing, piston.block_id)
        await broadcast_block_packet(world, position, packet, valid=lambda: world.get_block(*position) == base_state)

    async def _start(self, context, position, piston, *, spit=False):
        world = context.instance
        front = offset(position, FACES[piston.facing])
        extending = not piston.extended
        border = getattr(world.server, '_world_border', None)
        bounds = border.bounds(world) if border is not None else None

        def inside(pos):
            return context.inside(pos) and (bounds is None or contains_block(bounds, pos))

        if not context.inside(front):
            return
        existing_head = context.read(front) == piston.head
        plan = None
        if extending or piston.sticky and existing_head and not spit:
            plan = self.data.resolve(context.read, inside, position, piston.facing, extending)
        if extending and plan is None:
            return
        moves, broken = plan if plan is not None else ({}, {})
        travel = FACES[piston.facing if extending else piston.facing ^ 1]
        motion = Motion(piston, extending, self.owner._now_tick(), {},
                        actor_motion=any(self.entities.providers()))
        for cell in broken:
            context.put(cell, 0)
        for cell in moves:
            context.put(cell, 0)
        if extending:
            context.put(position, piston.toggled)
            motion.blocks[front] = MovingBlock(piston.moving, piston.head, True)
            action = self.data.extend
        else:
            if existing_head:
                context.put(front, 0)
            motion.blocks[position] = MovingBlock(piston.moving, piston.toggled, True)
            action = self.data.drop if spit else self.data.contract
        for cell, previous in moves.items():
            motion.blocks[offset(cell, travel)] = MovingBlock(piston.cargo, previous, False)
        for cell, block in motion.blocks.items():
            context.put(cell, block.marker)
        key = world, position, TASK
        lease = self.owner._reserve(key)
        if lease is None:
            return
        drops = None
        try:
            drops = self._drops(context, broken)
            if drops is not None:
                drops.prepare()
            if not await self.owner._commit(
                context, drops=drops, on_commit=lambda: self._attach(world, position, motion, lease),
                before_publish=lambda: self._effect(world, position, motion, action),
            ):
                return
            sound = 'extend' if extending else 'contract'
            pitch = .6 + random.random() * (.25 if extending else .15)
            await broadcast_block_sound(world, position, ('minecraft:block.piston.' + sound, 4, .5, pitch, 16.))
        except MemoryError:
            self.owner.capacity_hits += 1
        finally:
            lease.abort()
            if drops is not None:
                drops.abort()

    async def _finish(self, world, position, motion, *, check=True):
        context = _Context(world)
        base = self.data.bases.get(context.read(position))
        for cell, block in motion.blocks.items():
            if context.read(cell) != block.marker:
                continue
            final = self.data.dry(block.state)
            if block.source and motion.extending and base is not self.data.bases[motion.piston.toggled]:
                final = 0
            context.put(cell, final)
        self._forget(world, position, motion)
        await self.owner._commit(context)
        if check and self.owner._live(world) and context.instance.get_block(*position) in self.data.bases:
            self.check(world, position)

    async def run(self, context, position, piston):
        world = context.instance
        motion = self.phases.get((world, position))
        if motion is not None:
            elapsed = self.owner._now_tick() - motion.start
            if (motion.extending and piston is self.data.bases[motion.piston.toggled]
                    and elapsed < self.data.motion_ticks and not self._powered(context, position, piston.facing)):
                await self._finish(world, position, motion, check=False)
                if self.owner._live(world):
                    current = _Context(world)
                    if self.data.bases.get(current.read(position)) is piston and not self._powered(current, position, piston.facing):
                        await self._start(current, position, piston, spit=piston.sticky)
                return
            if motion.actor_motion:
                while motion.steps < min(elapsed, self.data.motion_ticks):
                    tick = motion.start + motion.steps + 1
                    revision = motion.revision
                    changes = self.entities.prepare(world, motion, tick)
                    motion.steps += 1
                    await self.entities.publish(world, position, motion, revision, changes)
                    if self.phases.get((world, position)) is not motion or not self.owner._live(world):
                        return
            if self.owner.clock() >= self._deadline(motion) and (not motion.actor_motion or motion.steps == self.data.motion_ticks):
                await self._finish(world, position, motion)
            else:
                self.owner._schedule((world, position, TASK), deadline=self._next_step(motion))
            return
        if piston is not None and self._powered(context, position, piston.facing) != piston.extended:
            await self._start(context, position, piston)

    async def close(self):
        for (world, position), motion in tuple(self.phases.items()):
            await self._finish(world, position, motion, check=False)
        self.observed.clear()
