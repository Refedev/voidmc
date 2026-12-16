"""Random-tick plant growth for confirmed chunks within simulation distance."""
from dataclasses import dataclass, field
import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (BlocksChangedEvent, ChunkPreparedEvent, GameRulesChangedEvent, PlayerLeaveEvent,
                      PlayerViewEvent, PlayerWorldResetEvent, ServerDistancesChangedEvent)
from ..gamerules import world_game_rule
from ..log import get_logger
from ..protocol.buffer import ProtocolError
from ..world.copper import is_oxidizable, next_oxidation, oxidation_stage
from ..world.growth import BEETROOT, CROP, FARMLAND, STEM, growth_rules, mask_position, section_masks
from ..world.lighting import CooperativeWork
from .block_interaction import broadcast_changes
from .sugar_cane import prepare_cane_checks


@dataclass(eq=False, slots=True)
class _Section:
    key: tuple
    index: int
    mask: int
    draw: int = 0


@dataclass(eq=False, slots=True)
class _Chunk:
    key: tuple
    sections: dict = field(default_factory=dict)
    # Changes that arrived while the prepared packet was being inspected.
    overlay: dict | None = None
    waiting: int = 0


class NaturalGrowthModule:
    """Bounded random attempts over the plant cells present in active sections."""

    def __init__(self, *instances, random_tick_speed=None, max_chunks=1024, max_sections=4096,
                 rng=None, clock=time.monotonic, auto_tick=True, raining=None):
        for value, name, upper in ((max_chunks, 'max_chunks', 4096), (max_sections, 'max_sections', 8192)):
            if type(value) is not int or not 1 <= value <= upper:
                raise ValueError(f'{name} must be 1..{upper}')
        if random_tick_speed is not None and (type(random_tick_speed) is not int or not 0 <= random_tick_speed <= 64):
            raise ValueError('random_tick_speed must be 0..64')
        if raining is not None and not callable(raining):
            raise ValueError('raining must be a synchronous callable')
        self.instances = set(instances)
        self._all_worlds = not instances
        self.speed = random_tick_speed
        self._world_speed = random_tick_speed is None
        self.rng = rng if rng is not None else random.Random()
        self.clock, self.raining = clock, raining
        self.max_chunks, self.max_sections = max_chunks, max_sections
        self.queue = DeadlineQueue(self._tick_section, capacity=max_sections+4, fanout=4, auto=auto_tick, clock=clock)
        self._context = None
        self._chunks = {}
        self._waiting = {}
        self._copper_blocks = {}
        self._wait_count = self.section_count = self.skipped = 0

    def setup(self, context):
        if self._context is not None:
            raise ValueError('growth module is already installed')
        self.server = context.server
        if getattr(self.server, '_natural_growth', None) is not None:
            raise ValueError('growth is already installed on this server')
        if any(self.server.instances.get(world.name) is not world for world in self.instances):
            raise ValueError('growth instances must belong to this server')
        if self.speed != 0:
            self.rules = growth_rules()
        if self.speed is None:
            self.speed = self.rules.default_speed
        self._context = context
        self.server._natural_growth = self
        if self.speed:
            context.on(ChunkPreparedEvent, self._on_prepared)
            context.on(ServerDistancesChangedEvent, self._on_distances, priority=-100)
            context.on(PlayerViewEvent, self._on_view)
            context.on(PlayerLeaveEvent, self._on_leave)
            context.on(PlayerWorldResetEvent, self._on_leave)
            context.add_cleanup(self.server.observe_block_commits(self._on_commits))
            context.add_cleanup(self.server.observe_instance_removals(self._forget_world))
            if self._world_speed:
                context.on(GameRulesChangedEvent, self._on_speed)
        context.add_async_cleanup(self.close)

    def _live(self, world):
        return (self._context is not None and not self._context._closed and self.speed
                and (self._all_worlds or world in self.instances) and self.server.instances.get(world.name) is world)

    def _watched(self, key, *, simulate=False):
        world, cx, cz = key
        radius = self.server.cfg.simulation_distance
        for player in world.players:
            if (player.instance is not world or player.connection.closing or not player.connection.play_joined
                or player.game_mode == 3 or not player.has_chunk(cx, cz)):
                continue
            if not simulate:
                return True
            x, _, z = player.position
            if max(abs(math.floor(x)//16-cx), abs(math.floor(z)//16-cz)) <= radius:
                return True
        return False

    def _new_chunk(self, key):
        if len(self._chunks) >= self.max_chunks:
            self.skipped += 1
            return None
        chunk = self._chunks[key] = _Chunk(key)
        return chunk

    def _mark_waiting(self, player, chunk):
        pending = self._waiting.get(player)
        if pending is not None and chunk in pending:
            return True
        if self._wait_count >= self.max_chunks:
            self.skipped += 1
            return False
        self._waiting.setdefault(player, set()).add(chunk)
        self._wait_count += 1
        chunk.waiting += 1
        return True

    async def _on_prepared(self, event):
        player, world = event.player, event.instance
        if player.instance is not world or not self._live(world):
            return
        key = world, event.cx, event.cz
        chunk = self._chunks.get(key)
        if chunk is not None:
            self._mark_waiting(player, chunk)
            return
        chunk = self._new_chunk(key)
        if chunk is None:
            return
        if not self._mark_waiting(player, chunk):
            self._drop(chunk)
            return
        await self._capture(chunk, event.section_data)

    async def _capture(self, chunk, raw):
        chunk.overlay = {}
        world = chunk.key[0]
        work = CooperativeWork()
        try:
            for index, mask in section_masks(world.encoder, raw, self.rules.flags):
                if self._chunks.get(chunk.key) is not chunk:
                    return False
                self._set_mask(chunk, index, mask)
                await work.pause()
        except (ProtocolError, ValueError):
            self.skipped += 1
            self._drop(chunk)
            get_logger('natural_growth').debug('A chunk snapshot could not be indexed')
            return False
        except BaseException:
            self._drop(chunk)
            raise
        if self._chunks.get(chunk.key) is not chunk:
            return False
        overlay, chunk.overlay = chunk.overlay, None
        for index, (added, removed) in overlay.items():
            section = chunk.sections.get(index)
            mask = section.mask if section is not None else 0
            self._set_mask(chunk, index, (mask | added) & ~removed)
        self._refresh(chunk)
        return True

    async def refresh_chunk(self, world, cx, cz):
        """Index an already confirmed chunk after an application-side reload."""
        key = world, cx, cz
        if not self._live(world) or not self._watched(key):
            return False
        packet = await world.chunk_async(cx, cz)
        if not self._live(world) or not self._watched(key):
            return False
        chunk = self._chunks.get(key)
        if chunk is None:
            chunk = self._new_chunk(key)
        elif chunk.overlay is not None:
            return False
        if chunk is None:
            return False
        self._clear_sections(chunk)
        return await self._capture(chunk, packet.section_data)

    def _release_waiting(self, player):
        for chunk in self._waiting.pop(player, ()):
            self._wait_count -= 1
            chunk.waiting -= 1
            self._refresh(chunk)

    def _on_distances(self, event):
        for chunk in tuple(self._chunks.values()):
            self._refresh(chunk)

    def _on_view(self, event):
        world = event.player.instance
        if event.confirmed:
            self._release_waiting(event.player)
            for cx, cz in event.confirmed:
                chunk = self._chunks.get((world, cx, cz))
                if chunk is not None:
                    self._refresh(chunk)
        else:
            for chunk in tuple(self._chunks.values()):
                if chunk.key[0] is world:
                    self._refresh(chunk)

    def _on_leave(self, event):
        self._release_waiting(event.player)
        for chunk in tuple(self._chunks.values()):
            self._refresh(chunk)

    def _on_speed(self, event):
        if 'random_tick_speed' in event.names:
            for chunk in tuple(self._chunks.values()):
                if chunk.key[0] is event.instance:
                    for section in chunk.sections.values():
                        self.queue.discard(section)
                    self._refresh(chunk)

    def _forget_world(self, world):
        self._clear_world(world)
        self.instances.discard(world)

    def _clear_world(self, world):
        for chunk in tuple(self._chunks.values()):
            if chunk.key[0] is world:
                self._drop(chunk)

    def _clear_sections(self, chunk):
        for section in chunk.sections.values():
            self.queue.discard(section)
        self.section_count -= len(chunk.sections)
        chunk.sections.clear()

    def _drop(self, chunk):
        if self._chunks.get(chunk.key) is chunk:
            self._chunks.pop(chunk.key)
            self._clear_sections(chunk)
            chunk.overlay = None

    def _refresh(self, chunk):
        if self._chunks.get(chunk.key) is not chunk or chunk.overlay is not None or not self._live(chunk.key[0]):
            return
        if not chunk.waiting and (not chunk.sections or not self._watched(chunk.key)):
            self._drop(chunk)
            return
        active = self._tick_speed(chunk.key[0]) and self._watched(chunk.key, simulate=True)
        for section in chunk.sections.values():
            if active:
                if section not in self.queue.slots:
                    self._schedule(section)
            else:
                self.queue.discard(section)

    def _set_mask(self, chunk, index, mask):
        section = chunk.sections.get(index)
        if section is None:
            if not mask:
                return False
            if self.section_count >= self.max_sections:
                self.skipped += 1
                return False
            chunk.sections[index] = _Section(chunk.key, index, mask)
            self.section_count += 1
        elif section.mask != mask:
            self.queue.discard(section)
            if mask:
                section.mask = mask
            else:
                chunk.sections.pop(index)
                self.section_count -= 1
        else:
            return False
        return True

    def _on_commits(self, world, changes, reset):
        if not self._live(world):
            return
        if changes is None:
            if reset is None:
                self._clear_world(world)
                for key in [k for k in self._copper_blocks if k[0] is world]:
                    self._copper_blocks.pop(key, None)
                    self.queue.discard(("copper", *key))
            elif (chunk := self._chunks.get((world, *reset))) is not None:
                self._drop(chunk)
                cx, cz = reset
                for key in [k for k in self._copper_blocks if k[0] is world and (k[1][0] // 16, k[1][2] // 16) == (cx, cz)]:
                    self._copper_blocks.pop(key, None)
                    self.queue.discard(("copper", *key))
            return
        dirty = set()
        for x,y,z,state in changes:
            pos = (x, y, z)
            if is_oxidizable(state):
                self._schedule_copper(world, pos)
            elif (world, pos) in self._copper_blocks:
                self._copper_blocks.pop((world, pos), None)
                self.queue.discard(("copper", world, pos))
            key = world, x//16, z//16
            group = self.rules.flags[state]
            chunk = self._chunks.get(key)
            if chunk is None and group and self._watched(key):
                chunk = self._new_chunk(key)
            if chunk is None:
                continue
            index, ly = divmod(y-world.encoder.min_y,16)
            tag = 1 << ((ly*16+z%16)*16+x%16)
            if chunk.overlay is not None:
                added, removed = chunk.overlay.get(index, (0,0))
                chunk.overlay[index] = (added | tag, removed & ~tag) if group else (added & ~tag, removed | tag)
                continue
            section = chunk.sections.get(index)
            mask = section.mask if section is not None else 0
            if self._set_mask(chunk, index, (mask | tag) if group else (mask & ~tag)):
                dirty.add(chunk)
        for chunk in dirty:
            self._refresh(chunk)

    def _schedule(self, section, after=None):
        speed = self._tick_speed(section.key[0])
        if not speed:
            return
        count = section.mask.bit_count()
        # Under uniform draws, skipping misses is exactly a geometric wait.
        skips = 1 if count == 4096 else 1 + int(
            math.log1p(-self.rng.random()) / math.log1p(-count/4096))
        tick = math.floor(self.clock()*20)
        cursor = tick * speed
        if after is not None:
            cursor = max(after, (tick-1)*speed)
        section.draw = cursor + skips
        due = (section.draw + speed - 1) // speed
        self.queue.set(section, due/20)

    def _tick_speed(self, world):
        return min(64, world_game_rule(world, 'random_tick_speed', self.speed)) if self._world_speed else self.speed

    def _schedule_copper(self, world, pos):
        speed = self._tick_speed(world)
        if not speed or not self._live(world) or not self._watched((world, pos[0] // 16, pos[2] // 16), simulate=True):
            return
        key = (world, pos)
        if key not in self._copper_blocks and len(self._copper_blocks) >= self.max_sections:
            return
        self._copper_blocks[key] = True
        draw_delay = max(0.05, (4096.0 / (20.0 * max(1, speed))) * max(0.25, -math.log1p(-self.rng.random() * 0.99)))
        self.queue.set(("copper", world, pos), self.clock() + draw_delay)

    async def _tick_copper(self, world, pos):
        key = (world, pos)
        if not self._live(world) or not self._watched((world, pos[0] // 16, pos[2] // 16), simulate=True):
            self._copper_blocks.pop(key, None)
            return
        old = world.get_block(*pos)
        nxt = next_oxidation(old)
        if nxt is None:
            self._copper_blocks.pop(key, None)
            return
        my_stage = oxidation_stage(old)
        if self.rng.random() < 0.05688889:
            lower = higher = same = 0
            x0, y0, z0 = pos
            for dx in range(-4, 5):
                rem = 4 - abs(dx)
                for dy in range(-rem, rem + 1):
                    rem2 = rem - abs(dy)
                    for dz in range(-rem2, rem2 + 1):
                        if dx == 0 and dy == 0 and dz == 0:
                            continue
                        st = world.get_block(x0 + dx, y0 + dy, z0 + dz)
                        ost = oxidation_stage(st)
                        if ost is None:
                            continue
                        if ost < my_stage:
                            lower += 1
                            break
                        if ost > my_stage:
                            higher += 1
                        else:
                            same += 1
                    if lower:
                        break
                if lower:
                    break
            if lower == 0:
                total = higher + same
                chance = (0.75 if my_stage == 0 else 1.0) * (higher + 1) / (total + 1)
                if self.rng.random() < chance:
                    if world.set_blocks(((pos[0], pos[1], pos[2], nxt, False),), expected={pos: old}):
                        events = self.server.events
                        if events.has(BlocksChangedEvent):
                            await events.emit(BlocksChangedEvent(world, ((pos, old, nxt),)))
                        await broadcast_changes(world, {pos: nxt}, previous={pos: old})
                        if next_oxidation(nxt) is None:
                            self._copper_blocks.pop(key, None)
                            return
        self._schedule_copper(world, pos)

    def _current(self, section):
        chunk = self._chunks.get(section.key)
        return (chunk is not None and chunk.sections.get(section.index) is section
                and self._live(section.key[0]) and self._tick_speed(section.key[0])
                and self._watched(section.key, simulate=True))

    async def _tick_section(self, section):
        if isinstance(section, tuple) and len(section) == 3 and section[0] == "copper":
            await self._tick_copper(section[1], section[2])
            return
        if not self._current(section):
            return
        draw = section.draw
        cell = mask_position(section.mask, self.rng.randrange(section.mask.bit_count()))
        world, cx, cz = section.key
        y = world.encoder.min_y + 16*section.index + (cell >> 8)
        position = cx*16+(cell & 15), y, cz*16+((cell >> 4) & 15)
        await self._attempt(section, position)
        if self._current(section) and section not in self.queue.pending:
            self._schedule(section, after=draw)

    async def _attempt(self, section, position):
        world = section.key[0]
        old = world.get_block(*position)
        group = self.rules.flags[old]
        light = 15
        lighting = world.lighting
        if group in (CROP, BEETROOT, STEM) and lighting is not None:
            revision = lighting.revision
            try:
                light = max(await lighting.levels(world, *position))
            except MemoryError:
                return
            except RuntimeError:
                if world.lighting is not lighting or not lighting._active:
                    return
                raise
            if (not self._current(section) or world.lighting is not lighting or lighting.revision != revision
                or world.get_block(*position) != old):
                return
        rain = False
        if group == FARMLAND and self.raining is not None:
            x,y,z=position
            rain = bool(self.raining(world,(x,y+1,z)))
            if not self._current(section) or world.get_block(*position) != old:
                return
        plan = self.rules.plan(world, position, self.rng, light=light, rain=rain)
        if not plan.changes:
            return
        checks = prepare_cane_checks(world, plan.changes)
        try:
            changes = ((*pos,state,self.rules.blocks.basic.fluid(state)) for pos,state in plan.changes.items())
            if not world.set_blocks(changes, expected=plan.expected):
                return
            if checks is not None:
                checks.commit()
        finally:
            if checks is not None:
                checks.abort()
        events = self.server.events
        try:
            if events.has(BlocksChangedEvent):
                await events.emit(BlocksChangedEvent(world,tuple(
                    (pos,plan.expected[pos],new) for pos,new in plan.changes.items())))
        finally:
            await broadcast_changes(world,plan.changes,previous=plan.expected)

    async def tick(self):
        return await self.queue.step()

    async def close(self):
        if getattr(self.server, '_natural_growth', None) is self:
            del self.server._natural_growth
        await self.queue.close()
        self._chunks.clear()
        self._waiting.clear()
        self._copper_blocks.clear()
        self.instances.clear()
        self._wait_count = self.section_count = 0
