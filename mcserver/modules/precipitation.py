"""Bounded world surface effects for Java 26.1 rain, snow and ice."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (ServerDistancesChangedEvent, BlocksChangedEvent, ChunkPreparedEvent, GameRulesChangedEvent, PlayerLeaveEvent,
                      PlayerViewEvent, PlayerWorldResetEvent, WeatherChangedEvent)
from ..gamerules import world_game_rule
from ..player import Player
from ..protocol.buffer import ProtocolError
from ..world.blocks import AIR_STATES
from ..world.border import PLAYER_HALF_WIDTH
from ..world.light_data import light_data
from ..world.lighting import sample_light
from ..world.precipitation import ALL_EFFECTS, ACCUMULATE, FILL, FREEZE, SUPPORT, WATER, precipitation_data
from ..world.weather import TICKS_PER_SECOND
from ..world.weather_climate import NONE, RAIN, SNOW, chunk_column_height, climate_data, column_height
from .block_interaction import broadcast_changes
from .block_rules import FACES, offset
from .sugar_cane import prepare_cane_checks


_RULES = frozenset(('random_tick_speed', 'max_snow_accumulation_height'))
_UNCHECKED = 8 | ALL_EFFECTS


@dataclass(slots=True)
class _Schedule:
    chunks: tuple
    speed: int
    tick: int = 0
    slot: int = 0


class PrecipitationModule:
    """Sample only acknowledged simulation chunks with potential surface effects."""

    def __init__(self, weather, *instances, entities=None, max_chunks=1024, auto=True, clock=time.monotonic,
                 random_source=None):
        if type(max_chunks) is not int or not 1 <= max_chunks <= 4096:
            raise ValueError('max_chunks must be 1..4096')
        if not callable(clock):
            raise ValueError('clock must be callable')
        self.weather, self.instances = weather, set(instances)
        self.entities = entities
        self._all_worlds = not instances
        self.max_chunks, self.auto, self.clock = max_chunks, auto, clock
        self.random = random.Random() if random_source is None else random_source
        self.server, self.queue = None, None
        self._active = False
        self._records = OrderedDict()
        self._schedules = {}
        self.skipped = 0

    def setup(self, context):
        server = context.server
        if self.queue is not None or hasattr(server, '_precipitation'):
            raise ValueError('install one new precipitation module per server')
        if self.weather.server is not server or not self.weather._active:
            raise ValueError('install the matching weather module first')
        if self.entities is not None and (self.entities.server is not server or not self.entities._active):
            raise ValueError('install the matching living-entity module first')
        if any(not self.weather.supports(world) for world in self.instances):
            raise ValueError('precipitation worlds must support weather on this server')
        self.data, self.climate = precipitation_data(), climate_data()
        light_data()  # Shared height flags are ready before the first connected client.
        self.profiles = self.climate.profiles(server)
        self._radius = min(server.cfg.simulation_distance, server.cfg.view_distance)
        self.queue = DeadlineQueue(self._run, capacity=self.max_chunks + 16, fanout=4, auto=self.auto, clock=self.clock)
        self.server, self._active = server, True
        server._precipitation = self
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.weather._context.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_chunk_invalidations(self._invalidate))
        context.add_cleanup(server.observe_instance_removals(self._remove_world))
        context.on(ChunkPreparedEvent, self._on_chunk)
        context.on(ServerDistancesChangedEvent, self._on_distances, priority=-100)
        context.on(PlayerViewEvent, self._on_view)
        context.on(PlayerWorldResetEvent, self._on_view)
        context.on(PlayerLeaveEvent, self._on_leave)
        context.on(GameRulesChangedEvent, self._on_rules)
        context.on(WeatherChangedEvent, self._on_weather)
        for world in server.instances.values():
            if world.players:
                self._invalidate(world, None, None)

    def _release(self):
        del self.server._precipitation
        self.server = None

    def _world(self, world):
        return (self._active and world is not None and (self._all_worlds or world in self.instances)
                and self.weather.supports(world))

    @staticmethod
    def _sea(world):
        return getattr(world.generator, 'sea_level', 63)

    @staticmethod
    def _players(world):
        return (player for player in world.players if player.instance is world and player.game_mode != 3
                and player.connection.play_joined and not player.connection.closing)

    def _within_simulation(self, player, cx, cz):
        x, _, z = player.position
        return max(abs(cx - math.floor(x)//16), abs(cz - math.floor(z)//16)) <= self._radius

    def _watched(self, world, cx, cz):
        return any(self._within_simulation(player, cx, cz) and player.has_chunk(cx, cz)
                   for player in self._players(world))

    def _speed(self, world):
        return min(64, world_game_rule(world, 'random_tick_speed', 3))

    def _limit(self, world):
        return world_game_rule(world, 'max_snow_accumulation_height', 1)

    def _effects(self, world):
        if not self.weather.snapshot(world).raining:
            return FREEZE
        return ALL_EFFECTS if self._limit(world) else FREEZE | FILL

    def _record(self, key, flags):
        before = self._records.get(key, 0)
        if flags:
            if not before and len(self._records) == self.max_chunks:
                victim = next((row for row in self._records if not self._watched(*row)), None)
                if victim is None:
                    self.skipped += 1
                    return False
                self._records.pop(victim)
                self._arm(victim[0])
            self._records[key] = flags
            self._records.move_to_end(key)
        elif before:
            del self._records[key]
        return before != flags

    def _on_chunk(self, event):
        world, cx, cz = event.instance, event.cx, event.cz
        if not self._world(world):
            return
        try:
            current = world._modified.get((cx, cz))
            flags = (self.data.survey(world.encoder, event.section_data, self.profiles, self._sea(world))
                     if current is None else self.data.survey_blocks(current, world.encoder, self.profiles, self._sea(world)))
        except (ProtocolError, ValueError, IndexError):
            self.skipped += 1
            return
        if self._record((world, cx, cz), flags) and self._watched(world, cx, cz):
            self._arm(world)

    def _changed(self, world, cx, cz):
        key = world, cx, cz
        if key not in self._records and not any(self._within_simulation(player, cx, cz) for player in self._players(world)):
            return False
        blocks = world._modified.get((cx, cz))
        flags = (_UNCHECKED if blocks is None else
                 self.data.survey_blocks(blocks, world.encoder, self.profiles, self._sea(world)))
        return self._record(key, flags)

    def _invalidate(self, world, cx, cz):
        if not self._world(world):
            return
        if cx is not None:
            if self._changed(world, cx, cz):
                self._arm(world)
            return
        # A whole-world invalidation can also expose new generator output.
        current = {(cx, cz) for owner, cx, cz in self._records if owner is world}
        for player in self._players(world):
            x, _, z = player.position
            cx, cz = math.floor(x)//16, math.floor(z)//16
            for nz in range(cz - self._radius, cz + self._radius + 1):
                for nx in range(cx - self._radius, cx + self._radius + 1):
                    if len(current) >= self.max_chunks:
                        break
                    current.add((nx, nz))
        if current:
            for nx, nz in current:
                self._changed(world, nx, nz)
            self._arm(world)

    def _on_distances(self, event):
        if self._radius == event.active_radius:
            return
        self._radius = event.active_radius
        # Keep surveyed flags for confirmed chunks outside simulation range.
        for world in self.server.instances.values():
            if world.players or world in self._schedules:
                self._arm(world)

    def _on_view(self, event):
        self._arm(event.player.instance)

    def _on_leave(self, event):
        world = event.player.instance
        if world is not None and not world.players:
            self._clear_world(world)
        else:
            self._arm(world)

    def _on_weather(self, event):
        self._arm(event.instance)

    def _on_rules(self, event):
        if not _RULES.isdisjoint(event.names):
            self._arm(event.instance)

    def _arm(self, world):
        speed = self._speed(world) if world is not None and self._world(world) else 0
        chunks = ()
        if speed:
            effects = self._effects(world)
            chunks = tuple(sorted((cx, cz) for (owner, cx, cz), flags in self._records.items()
                                  if owner is world and flags & effects and self._watched(owner, cx, cz)))
        old = self._schedules.get(world)
        if not chunks:
            if old is not None:
                del self._schedules[world]
                self.queue.discard(world)
        elif old is None or old.speed != speed or old.chunks != chunks:
            schedule = self._schedules[world] = _Schedule(chunks, speed)
            now = math.floor(self.clock() * TICKS_PER_SECOND)
            self._next(schedule, now + 1, 0)
            self.queue.set(world, schedule.tick / TICKS_PER_SECOND)

    def _next(self, schedule, tick, offset):
        schedule.tick, schedule.slot = self.data.next_trial(tick, offset, len(schedule.chunks) * schedule.speed,
                                                            self.random.random())

    async def _run(self, world):
        schedule = self._schedules.get(world)
        if schedule is None:
            return
        if not self._world(world) or self._speed(world) != schedule.speed:
            self._arm(world)
            return
        for _ in range(8):
            now = math.floor(self.clock() * TICKS_PER_SECOND + 1e-6)
            if schedule.tick > now:
                break
            cx, cz = schedule.chunks[schedule.slot // schedule.speed]
            self._next(schedule, max(now, schedule.tick), schedule.slot + 1 if now <= schedule.tick else 0)

            def current():
                return self._schedules.get(world) is schedule and self._world(world) and self._watched(world, cx, cz)

            if current():
                key = world, cx, cz
                flags = self._records.get(key, 0)
                if flags == _UNCHECKED:
                    blocks = world._read_blocks(cx, cz)
                    flags = self.data.survey_blocks(blocks, world.encoder, self.profiles, self._sea(world))
                    if self._record(key, flags):
                        self._arm(world)
                if flags & self._effects(world) and current():
                    x, z = cx*16 + self.random.randrange(16), cz*16 + self.random.randrange(16)
                    await self._sample(world, x, z, current)
            else:
                self._arm(world)
            if self._schedules.get(world) is not schedule:
                return
        self.queue.set(world, schedule.tick / TICKS_PER_SECOND)

    async def sample_column(self, world, x, z):
        """Run one explicit native surface attempt at integer world coordinates."""
        if not self._world(world) or any(type(v) is not int or abs(v) >= 30000000 for v in (x, z)):
            raise ValueError('precipitation requires a valid column in an enabled world')
        return await self._sample(world, x, z, lambda: self._world(world))

    def raining_at(self, world, position):
        """Check whether a block position is exposed to liquid precipitation."""
        if not self._world(world) or not self.weather.snapshot(world).raining:
            return False
        x, y, z = position
        edge = world.encoder
        if abs(x) >= 30000000 or abs(z) >= 30000000 or y < edge.min_y:
            return False
        profile = self.profiles[world.get_biome(x, min(y, edge.min_y + edge.height - 1), z)]
        return self.climate.kind(profile, position, self._sea(world)) == RAIN and y >= column_height(world, x, z)

    def wet_actor(self, actor):
        world = actor.instance
        if not self._world(world) or not self.weather.snapshot(world).raining:
            return False
        x, y, z = actor.position
        bx, bz = math.floor(x), math.floor(z)
        if isinstance(actor, Player):
            motion = getattr(self.server, '_player_motion', None)
            state = None if motion is None else motion._states.get(actor)
            height = 1.8 if state is None else motion._solvers[state.pose].height
        else:
            height = actor.height
        return any(self.raining_at(world, (bx, row, bz)) for row in (math.floor(y), math.floor(y + height)))

    async def _sample(self, world, x, z, current):
        if not (abs(x) < 30000000 and abs(z) < 30000000):
            return False
        cx, cz, lx, lz = x//16, z//16, x & 15, z & 15
        blocks = world._read_blocks(cx, cz)
        y = chunk_column_height(blocks, lx, lz)
        low = y - 1
        if y == blocks.min_y:
            return False
        inside = y < blocks.min_y + blocks.height
        floor, top = blocks.get_block(lx, low, lz), blocks.get_block(lx, y, lz) if inside else 0
        profile = self.profiles[blocks.get_biome(lx, y if inside else low, lz, world.encoder.biome_id)]
        rain, limit, sea = self.weather.snapshot(world).raining, self._limit(world), self._sea(world)
        floor_pos, top_pos = (x, low, z), (x, y, z)
        neighbours = {}
        freeze = floor == self.data.source_water and self.climate.cold(profile, floor_pos, sea)
        if freeze:
            for direction in FACES[2:]:
                pos = offset(floor_pos, direction)
                if abs(pos[0]) < 30000000 and abs(pos[2]) < 30000000:
                    neighbours[pos] = world.get_block(*pos)
            freeze = len(neighbours) < 4 or not all(self.data.state_flags(state) & WATER for state in neighbours.values())
        layers = self.data.layers.get(top, 0)
        snow = (rain and inside and limit and layers < limit and (layers or top in AIR_STATES)
                and self.data.state_flags(floor) & SUPPORT and self.climate.kind(profile, top_pos, sea) == SNOW)
        fill = self.climate.kind(profile, floor_pos, sea) if rain and floor in self.data.fill_states else NONE
        if not (freeze or snow or (floor, fill) in self.data.fills):
            return False
        lights = (0, 0)
        lighting = world.lighting
        current_blocks = blocks
        if lighting is not None and (freeze or snow):
            revision = lighting.revision
            try:
                packet = await lighting.chunk(world, cx, cz)
            except MemoryError:
                return False
            except RuntimeError:
                if world.lighting is not lighting or not lighting._active:
                    return False
                raise
            if world.lighting is not lighting or lighting.revision != revision:
                return False
            lights = tuple(sample_light(packet.light_data, x, at, z, min_y=blocks.min_y, height=blocks.height)[1]
                           if at < blocks.min_y + blocks.height else 0 for at in (low, y))
            current_blocks = world._read_blocks(cx, cz)
        if not current() or rain != self.weather.snapshot(world).raining or limit != self._limit(world):
            return False
        # The world/biome snapshot can change while lighting was being built.
        if current_blocks is not blocks and (chunk_column_height(current_blocks, lx, lz) != y
                or current_blocks.get_biome(lx, y if inside else low, lz, world.encoder.biome_id)
                != blocks.get_biome(lx, y if inside else low, lz, world.encoder.biome_id)):
            return False
        new_floor, new_top = self.data.outcome(floor, top, freeze=freeze, snow=snow, floor_kind=fill,
            neighbours=False, lights=lights, limit=limit,
            draw=lambda: math.floor(self.random.random() * (1 << 24)) / (1 << 24))
        previous, changes = {}, {}
        for pos, before, after in ((floor_pos, floor, new_floor), (top_pos, top, new_top)):
            if after != before:
                section = (pos[1] - blocks.min_y) // 16
                if section in current_blocks._unknown_fluids:
                    return False
                previous[pos], changes[pos] = before, after
        if not changes:
            return False
        expected = neighbours | {floor_pos: floor}
        if inside:
            expected[top_pos] = top
        try:
            cane = prepare_cane_checks(world, changes)
        except MemoryError:
            return False
        try:
            if not world.set_blocks(((*pos, state, False) for pos, state in changes.items()), expected=expected):
                return False
            if cane is not None:
                cane.commit()
        except MemoryError:
            return False
        finally:
            if cane is not None:
                cane.abort()
        try:
            if world.server.events.has(BlocksChangedEvent):
                await world.server.events.emit(BlocksChangedEvent(world, tuple(
                    (pos, previous[pos], state) for pos, state in changes.items())))
        finally:
            await broadcast_changes(world, changes, previous=previous)
        if layers and new_top != top and current() and world.get_block(*top_pos) == new_top:
            await self._lift(world, top_pos, layers)
        return True

    async def _lift(self, world, position, previous_layers):
        """An added layer raises actors overlapping its new collision band."""
        x, y, z = position
        bottom, raised = y + (previous_layers - 1)/8, y + previous_layers/8

        def current():
            return self._world(world) and world.get_block(*position) == self.data.snow[previous_layers]

        def destination(actor, half, height):
            ax, ay, az = actor.position
            if (ax + half > x and ax - half < x + 1 and az + half > z and az - half < z + 1
                    and ay < raised and ay + height > bottom):
                return ax, raised, az
            return None

        for player in tuple(self._players(world)):
            if player.connection.closing or player.instance is not world:
                continue
            target = destination(player, PLAYER_HALF_WIDTH, 1.8)
            if target is not None:
                if not current():
                    return
                try:
                    async with asyncio.timeout(.25):
                        await player.teleport(*target, *player.rotation)
                except (ConnectionError, OSError, TimeoutError):
                    await player.connection.close()
        if self.entities is not None and self.entities._active:
            for entity in self.entities.entities:
                if entity.instance is world and not entity.dead:
                    target = destination(entity, entity.width / 2, entity.height)
                    if target is not None:
                        if not current():
                            return
                        await self.entities.move(entity, target)

    def _clear_world(self, world):
        for row in tuple(self._records):
            if row[0] is world:
                del self._records[row]
        if self._schedules.pop(world, None) is not None:
            self.queue.discard(world)

    def _remove_world(self, world):
        self._clear_world(world)
        self.instances.discard(world)

    async def step(self):
        return await self.queue.step()

    async def close(self):
        if not self._active:
            return
        self._active = False
        await self.queue.close()
        self._schedules.clear()
        self._records.clear()
