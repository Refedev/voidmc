"""Opt-in 26.1 lightning, with no world tick or per-chunk storm state."""
import asyncio
from dataclasses import dataclass
import math
import random
import time
import uuid

from ..deadlines import DeadlineQueue
from ..events import (ServerDistancesChangedEvent, BlocksChangedEvent, ChunkPreparedEvent, PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent,
                      PlayerWorldResetEvent, WeatherChangedEvent)
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..player import Player
from ..protocol.packets.entities import RemoveEntities, SpawnEntity
from ..protocol.packets.gameplay import LevelEvent
from ..world.blocks import AIR_STATES
from ..world.border import DEFAULT_BORDER, contains_block
from ..world.experience import f32
from ..world.light_data import light_data
from ..world.lightning import BoltLife, lightning_data, rod_data, storm_sample
from ..world.weather_climate import RAIN, WORLD_SURFACE, climate_data, column_height
from .block_interaction import broadcast_changes
from .block_rules import FACES, NAMES, _Context, offset
from .entities import living_entity_types


_TICK_RATE = 20
_DAMAGE = 'minecraft:lightning_bolt'
_NO_STATE = 65535


@dataclass(slots=True, eq=False)
class _Bolt:
    world: object
    packet: SpawnEntity
    position: tuple
    chunk: tuple
    life: BoltLife
    visual_only: bool


@dataclass(frozen=True, slots=True)
class _Storm:
    tick: int
    slot: int
    players: int


def _ready(player, world):
    connection = player.connection
    return player.instance is world and connection.play_joined and not connection.closing


def _center(player):
    x, _, z = player.position
    return math.floor(x) // 16, math.floor(z) // 16


class LightningModule:
    """Spawn explicit bolts and optionally follow a WeatherModule's storms.

    Vitals, living entities and fire providers add their respective effects.
    The existing RedstoneModule can read powered lightning rod states.
    """

    def __init__(self, *, weather=None, vitals=None, entities=None, fire=None, max_bolts=64,
                 max_rods=1024, auto=True, clock=time.monotonic, random_source=None):
        if type(max_bolts) is not int or not 1 <= max_bolts <= 1024:
            raise ValueError('max_bolts must be 1..1024')
        if type(max_rods) is not int or not 1 <= max_rods <= 4096:
            raise ValueError('max_rods must be 1..4096')
        if not callable(clock):
            raise ValueError('clock must be callable')
        self.weather, self.vitals, self.entities, self.fire = weather, vitals, entities, fire
        self.max_bolts, self.max_rods = max_bolts, max_rods
        self.clock, self.auto = clock, auto
        self.random = random.Random() if random_source is None else random_source
        self.server = None
        self.queue = None
        self._active = False
        self._bolts, self._storms, self._seen, self._rods, self._pulses = {}, {}, {}, {}, {}
        self._rod_count = 0

    def setup(self, context):
        server = context.server
        if self.queue is not None or hasattr(server, '_lightning'):
            raise ValueError('install one new lightning module per server')
        if any(service.server is not server or not service._active
               for service in (self.weather, self.vitals, self.entities, self.fire) if service is not None):
            raise ValueError('install matching lightning providers first')
        if self.fire is not None and (self.fire.vitals is not self.vitals or self.fire.entities is not self.entities):
            raise ValueError('lightning and fire must share actor providers')
        self.data, self.rod = lightning_data(), rod_data()
        self.blocks, self.basic = interaction_data(), game_data()
        self._living_margin = max((f32(kind.width) / 2 for kind in living_entity_types().values()),
                                  default=0.) if self.entities is not None else 0.
        self._radius = min(server.cfg.simulation_distance, server.cfg.view_distance)
        self._side = 2 * self._radius + 1
        self._area = self._side ** 2
        self._tracking = min(self.data.tracking_blocks, 16 * server.cfg.view_distance)
        self.climate = climate_data() if self.weather is not None else None
        self._climates = self.climate.profiles(server) if self.climate is not None else ()
        # Finished pulses/bolts may publish while a replacement reserves its slot.
        capacity = self.max_bolts + self.max_rods + (self.weather.max_instances if self.weather else 0) + 16
        self.queue = DeadlineQueue(self._run, capacity=capacity, auto=self.auto, clock=self.clock)
        self.server, self._active = server, True
        server._lightning = self
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        context.add_cleanup(server.observe_instance_removals(self._remove_world))
        context.add_cleanup(server.observe_block_commits(self._on_blocks))
        context.on(ServerDistancesChangedEvent, self._on_distances, priority=-100)
        context.on(PlayerViewEvent, self._on_view)
        context.on(PlayerPositionEvent, self._on_position)
        context.on(PlayerLeaveEvent, self._on_reset)
        context.on(PlayerWorldResetEvent, self._on_reset)
        if self.weather is not None:
            light_data()  # Verify height flags during setup, before a storm samples terrain.
            context.on(WeatherChangedEvent, self._on_weather)
            context.on(ChunkPreparedEvent, self._on_chunk)
            for world in server.instances.values():
                if world.players:
                    self._arm_storm(world)

    def _release(self):
        del self.server._lightning
        self.server = None

    def _world(self, world):
        return self._active and self.server.instances.get(world.name) is world

    async def strike(self, world, position, *, visual_only=False):
        """Schedule a strike at an exact position and return its network entity ID.

        As in Java, a visual-only strike suppresses injury and ignition.
        Rod activation and copper cleaning still occur.
        """
        if not self._world(world):
            raise ValueError('lightning requires an active instance')
        position = tuple(position)
        if (len(position) != 3 or not all(type(n) in (int, float) and math.isfinite(n) for n in position)
                or type(visual_only) is not bool):
            raise ValueError('invalid lightning position or visual_only flag')
        x, y, z = position
        e = world.encoder
        if not (abs(x) < 30000000 and abs(z) < 30000000 and e.min_y <= y <= e.min_y + e.height):
            raise ValueError('lightning position outside dimension')
        if len(self._bolts) >= self.max_bolts:
            raise MemoryError('lightning bolt limit reached')
        identity = self.server.next_entity_id()
        packet = SpawnEntity(identity, uuid.uuid4(),
                             self.data.entity, x, y, z, 0, 0)
        bolt = _Bolt(world, packet, position, (math.floor(x) // 16, math.floor(z) // 16),
                     BoltLife(self.random.randrange(1, 4)), visual_only)
        self.queue.set(bolt, self.clock() + 1 / _TICK_RATE)
        self._bolts[identity] = bolt
        await self._refresh(world)
        return identity

    async def _on_distances(self, event):
        tracking = min(self.data.tracking_blocks, 16 * event.view_distance)
        if self._radius != event.active_radius:
            self._radius = event.active_radius
            self._side = 2 * self._radius + 1
            self._area = self._side ** 2
            # Pending sample indices use the old square and owner stride.
            for world in tuple(self._storms):
                self._storms.pop(world)
                self.queue.discard(world)
                self._arm_storm(world)
        if tracking != self._tracking:
            self._tracking = tracking
            for world in {bolt.world for bolt in self._bolts.values()}:
                await self._refresh(world)

    async def _on_view(self, event):
        player = event.player
        self._arm_storm(player.instance)
        if self._bolts or player in self._seen:
            await self._sync(player)

    async def _on_position(self, event):
        if self._bolts:
            await self._sync(event.player)

    def _on_reset(self, event):
        self._seen.pop(event.player, None)
        self._arm_storm(event.player.instance)

    def _on_weather(self, event):
        self._arm_storm(event.instance)

    def _near_view(self, player, bolt):
        x, _, z = player.position
        bx, _, bz = bolt.position
        return (abs(x - bx) <= self._tracking and abs(z - bz) <= self._tracking
                and player.has_chunk(*bolt.chunk))

    async def _send(self, player, factory):
        connection = player.connection
        try:
            async with asyncio.timeout(.25):
                await connection._send_current_packets(factory)
        except (TimeoutError, OSError, ConnectionError):
            await connection.close()

    async def _sync(self, player):
        world = player.instance

        def current():
            if not _ready(player, world):
                return ()
            before = self._seen.get(player, ())
            visible = {identity for identity, bolt in self._bolts.items()
                       if bolt.world is world and self._near_view(player, bolt)}
            gone = tuple(identity for identity in before if identity not in visible)
            added = tuple(self._bolts[identity].packet for identity in visible if identity not in before)
            if visible:
                self._seen[player] = visible
            else:
                self._seen.pop(player, None)
            return ((RemoveEntities(gone),) if gone else ()) + added

        await self._send(player, current)

    async def _refresh(self, world):
        viewers = tuple(player for player in world.players if _ready(player, world))
        for start in range(0, len(viewers), 16):
            await asyncio.gather(*(self._sync(player) for player in viewers[start:start + 16]))

    def _storm_players(self, world):
        players = []
        for player in world.players:
            if _ready(player, world) and player.game_mode != 3:
                # Interrupted views can have acknowledged positions without
                # a full square or a simple radial prefix.
                _, center, _, confirmed, _, watermark = player.chunk_view_token[:6]
                if (confirmed is not None or watermark is not None
                        or center is not None and player.has_chunk(*center)):
                    players.append(player)
        return sorted(players, key=lambda player: player.entity_id)

    def _arm_storm(self, world):
        if self.weather is None or not self._world(world):
            return
        players = self._storm_players(world) if self.weather.snapshot(world).thundering else ()
        if not players:
            if self._storms.pop(world, None) is not None:
                self.queue.discard(world)
        elif (storm := self._storms.get(world)) is None or storm.players != len(players):
            self._next_storm(world, len(players), math.floor(self.clock() * _TICK_RATE) + 1, 0)

    def _next_storm(self, world, players, tick, offset):
        tick, slot = storm_sample(tick, offset, self._area * players, self.random.random())
        self.queue.set(world, tick / _TICK_RATE)
        self._storms[world] = _Storm(tick, slot, players)

    def _in_simulation_view(self, player, cx, cz):
        x, z = _center(player)
        return max(abs(cx - x), abs(cz - z)) <= self._radius and player.has_chunk(cx, cz)

    async def _storm(self, world):
        storm = self._storms.get(world)
        if storm is None or not self._world(world) or not self.weather.snapshot(world).thundering:
            self._storms.pop(world, None)
            return
        players = self._storm_players(world)
        now = math.floor(self.clock() * _TICK_RATE + 1e-6)
        if len(players) != storm.players:
            self._arm_storm(world)
            return
        # Ignore historical trials after a stalled loop, and allow additional trials this tick.
        self._next_storm(world, len(players), max(now, storm.tick), storm.slot + 1 if now <= storm.tick else 0)
        owner, index = divmod(storm.slot, self._area)
        dx, dz = divmod(index, self._side)
        x, z = _center(players[owner])
        cx, cz = x + dx - self._radius, z + dz - self._radius
        if not players[owner].has_chunk(cx, cz) or any(self._in_simulation_view(player, cx, cz) for player in players[:owner]):
            return
        x = 16 * cx + self.random.randrange(16)
        z = 16 * cz + self.random.randrange(16)
        if abs(x) >= 30000000 or abs(z) >= 30000000 or len(self._bolts) >= self.max_bolts:
            return
        pos = self._target(world, x, z)
        border = getattr(self.server, '_world_border', None)
        bounds = DEFAULT_BORDER.final_bounds if border is None else border.bounds(world)
        if contains_block(bounds, pos) and self._raining_at(world, pos):
            await self.strike(world, (pos[0] + .5, pos[1], pos[2] + .5))

    def _target(self, world, x, z):
        surface = column_height(world, x, z)
        origin = x, surface, z
        nearby = []
        for pos in self._rods.get(world, ()):
            gap = sum((a - b) ** 2 for a, b in zip(pos, origin))
            if gap <= self.rod.radius ** 2:
                nearby.append((gap, pos))
        for _, (rx, ry, rz) in sorted(nearby):
            if column_height(world, rx, rz, WORLD_SURFACE) == ry + 1:
                return rx, ry + 1, rz
        box = (x - 3, surface - 3, z - 3, x + 4, world.encoder.min_y + world.encoder.height + 4, z + 4)
        targets = []
        for actor in self._actors(world, box):
            pos = tuple(map(math.floor, actor.position))
            if abs(pos[0]) < 30000000 and abs(pos[2]) < 30000000 and pos[1] >= column_height(world, pos[0], pos[2]):
                targets.append(pos)
        return self.random.choice(targets) if targets else origin

    def _raining_at(self, world, pos):
        x, y, z = pos
        if y < column_height(world, x, z):
            return False
        top = world.encoder.min_y + world.encoder.height - 1
        profile = self._climates[world.get_biome(x, min(y, top), z)]
        return self.climate.kind(profile, pos, getattr(world.generator, 'sea_level', 63)) == RAIN

    def _overlaps(self, actor, box):
        x, y, z = actor.position
        if isinstance(actor, Player):
            motion = getattr(self.server, '_player_motion', None)
            state = None if motion is None else motion._states.get(actor)
            solver = None if state is None else motion._solvers[state.pose]
            width, height = (f32(.6), f32(1.8)) if solver is None else (solver.width, solver.height)
        else:
            width, height = f32(actor.width), f32(actor.height)
        half = width / 2
        return (x + half > box[0] and y + height > box[1] and z + half > box[2]
                and x - half < box[3] and y < box[4] and z - half < box[5])

    def _actors(self, world, box):
        for player in world.players:
            if (_ready(player, world) and player.game_mode != 3 and self._overlaps(player, box)
                    and (self.vitals is None or not self.vitals.status(player)[1])):
                yield player
        entities = self.entities
        if entities is not None and entities._active:
            margin = self._living_margin
            for cx in range(math.floor(box[0] - margin) // 16, math.floor(box[3] + margin) // 16 + 1):
                for cz in range(math.floor(box[2] - margin) // 16, math.floor(box[5] + margin) // 16 + 1):
                    for key in entities._cells.get((world, cx, cz), ()):
                        actor = entities.get(key)
                        if not actor.dead and self._overlaps(actor, box):
                            yield actor

    async def _damage(self, bolt):
        world, (x, y, z) = bolt.world, bolt.position
        box = x - 3, y - 3, z - 3, x + 3, y + 9, z + 3
        for actor in tuple(self._actors(world, box)):
            provider = self.vitals if isinstance(actor, Player) else self.entities
            if provider is None or not provider._active:
                continue

            def current():
                return (self._world(world) and bolt.packet.entity_id in self._bolts and provider._active
                        and actor.instance is world and self._overlaps(actor, box))

            if not current():
                continue
            if self.fire is not None and self.fire._active:
                try:
                    burning = self.fire._burning.get(actor)
                    if burning is None:
                        await self.fire.ignite(actor, 8.)
                    else:
                        burning.ticks += 1
                except MemoryError:
                    pass  # Burning capacity must not suppress strike damage.
            if current():
                await provider.damage(actor, 5., damage_type=_DAMAGE, guard=current)
            if not isinstance(actor, Player) and current():
                creepers = getattr(provider, '_creepers', None)
                if creepers is not None:
                    await creepers.charge(actor)
                abilities = getattr(self.server, '_mob_abilities', None)
                if abilities is not None and abilities._active:
                    await abilities.on_lightning_strike(world, actor)

    def _on_chunk(self, event):
        world = event.instance
        if not self._world(world) or self._rod_count >= self.max_rods or not self.weather.supports(world):
            return
        cx, cz = event.cx * 16, event.cz * 16
        for x, y, z, _ in world.encoder.select_blocks(event.section_data, self.rod.states):
            pos = (cx + x, y, cz + z)
            if world.get_block(*pos) in self.rod.states:
                self._remember_rod(world, pos)
            if self._rod_count >= self.max_rods:
                break

    def _remember_rod(self, world, pos):
        if self._rod_count < self.max_rods:
            rods = self._rods.setdefault(world, set())
            if pos not in rods:
                rods.add(pos)
                self._rod_count += 1

    def _forget_rod(self, world, pos):
        rods = self._rods.get(world)
        if rods is not None and pos in rods:
            rods.remove(pos)
            self._rod_count -= 1
            if not rods:
                self._rods.pop(world)

    def _on_blocks(self, world, changes, reset):
        if not self._world(world):
            return
        if changes is None:
            self._forget_chunk(world, reset)
            return
        rods = self._rods.get(world, ())
        for x, y, z, state in changes:
            pos = x, y, z
            rod = self.rod.states.get(state)
            if rod is None:
                if pos in rods:
                    self._forget_rod(world, pos)
            elif self.weather is not None and self.weather.supports(world):
                self._remember_rod(world, pos)
            key = world, pos
            expected = self._pulses.get(key)
            if expected is not None and (rod is None or rod[1] != state or self.blocks.block(state) is not expected):
                del self._pulses[key]
                self.queue.discard(key)

    def _forget_chunk(self, world, chunk):
        def affected(pos):
            return chunk is None or (pos[0] // 16, pos[2] // 16) == chunk

        for pos in tuple(self._rods.get(world, ())):
            if affected(pos):
                self._forget_rod(world, pos)
        for key in tuple(self._pulses):
            if key[0] is world and affected(key[1]):
                del self._pulses[key]
                self.queue.discard(key)

    def _allow_ignition(self, world, pos):
        radius = world_game_rule(world, 'fire_spread_radius_around_player', 128)
        return radius == -1 or any(_ready(player, world) and player.game_mode != 3
                                   and math.dist(pos, player.position) < radius for player in world.players)

    def _place_fire(self, context, pos):
        if not context.inside(pos) or context.read(pos) not in AIR_STATES:
            return
        below = context.read(offset(pos, FACES[0]))
        flags = self.data.fire_flags(below)
        if flags & 2:
            state = self.blocks.by_name['soul_fire'].default
        else:
            fire = self.blocks.by_name['fire']
            if flags & 1 or self.blocks.supports(below, 1):
                state = fire.default
            else:
                sides = {name: bool(self.data.fire_flags(context.read(offset(pos, step))) & 1)
                         for name, step in zip(NAMES[1:], FACES[1:])}
                if not any(sides.values()):
                    return
                state = fire.state(**sides)
        context.put(pos, state)

    def _clean_copper(self, context, pos, particles):
        copper = self.data.copper(context.read(pos))
        if copper is None:
            return
        clean, _ = copper
        if clean != _NO_STATE:
            context.put(pos, clean)
        for _ in range(self.random.randrange(3, 6)):
            current = pos
            for _ in range(self.random.randrange(1, 9)):
                for _ in range(10):
                    candidate = offset(current, tuple(self.random.randrange(-1, 2) for _ in range(3)))
                    copper = self.data.copper(context.read(candidate))
                    if copper is not None and copper[0] != _NO_STATE:
                        if copper[1] != _NO_STATE:
                            context.put(candidate, copper[1])
                        particles.append(LevelEvent(self.rod.event, candidate, -1))
                        current = candidate
                        break
                else:
                    break

    def _prepare_terrain(self, bolt, first, ignite):
        world, (x, y, z) = bolt.world, bolt.position
        context = _Context(world)
        if ignite and not bolt.visual_only:
            origin = math.floor(x), math.floor(y), math.floor(z)
            if self._allow_ignition(world, origin):
                self._place_fire(context, origin)
                for _ in range(4 if first else 0):
                    pos = offset(origin, tuple(self.random.randrange(-1, 2) for _ in range(3)))
                    self._place_fire(context, pos)
        particles = []
        if not first:
            return context, particles, None
        pos = math.floor(x), math.floor(y - 1e-6), math.floor(z)
        state = context.read(pos)
        rod = self.rod.states.get(state)
        pulse = None
        if rod is not None:
            key = world, pos
            if key in self._pulses or len(self._pulses) < self.max_rods:
                context.put(pos, rod[1])
                particles.append(LevelEvent(self.rod.event, pos, rod[2]))
                pulse = key
        self._clean_copper(context, pos, particles)
        return context, particles, pulse

    def _commit_blocks(self, context):
        if not context.changes:
            return True
        try:
            return context.instance.set_blocks(
                ((*pos, value, self.basic.fluid(value)) for pos, value in context.changes.items()),
                expected=context.expected,
            )
        except MemoryError:
            return False

    async def _publish_blocks(self, context, particles=()):
        world, changes, previous = context.instance, context.changes, context.expected
        if changes:
            events = world.server.events
            try:
                if events.has(BlocksChangedEvent):
                    await events.emit(BlocksChangedEvent(world, tuple((pos, previous[pos], state) for pos, state in changes.items())))
            finally:
                await broadcast_changes(world, changes, previous=previous)
        if not particles or not self._world(world):
            return
        for player in tuple(world.players):
            def current():
                if not _ready(player, world) or not self._world(world):
                    return ()
                return tuple(event for event in particles if math.dist(player.position, event.location) < 64
                             and player.has_chunk(event.location[0] // 16, event.location[2] // 16))
            await self._send(player, current)

    async def _terrain(self, bolt, first, ignition):
        context, particles, key = self._prepare_terrain(bolt, first, ignition)
        if key is None:
            if self._commit_blocks(context):
                await self._publish_blocks(context, particles)
            return
        state = context.read(key[1])
        expected = self.blocks.block(state)
        before = self._pulses.get(key)
        lease = self.queue.reserve(key) if before is not expected else None
        self._pulses[key] = expected
        committed = False
        try:
            committed = self._commit_blocks(context)
            if not committed:
                return
            if lease is not None:
                lease.commit(self.clock() + self.rod.ticks / _TICK_RATE)
            await self._publish_blocks(context, particles)
        finally:
            if not committed:
                if before is None:
                    self._pulses.pop(key, None)
                else:
                    self._pulses[key] = before
            if lease is not None:
                lease.abort()

    def _power_off(self, key, expected):
        world, pos = key
        context = _Context(world)
        state = context.read(pos)
        rod = self.rod.states.get(state)
        if rod is not None and rod[1] == state and self.blocks.block(state) is expected:
            context.put(pos, rod[0])
        return context if self._commit_blocks(context) else None

    async def _run(self, key):
        if isinstance(key, _Bolt):
            await self._step_bolt(key)
        elif isinstance(key, tuple):
            expected = self._pulses.pop(key, None)
            if expected is not None and self._world(key[0]):
                context = self._power_off(key, expected)
                if context is not None:
                    await self._publish_blocks(context)
        else:
            await self._storm(key)

    async def _step_bolt(self, bolt):
        identity, world = bolt.packet.entity_id, bolt.world
        if not self._world(world) or identity not in self._bolts:
            return
        first = bolt.life.life == 2
        relight, removed = bolt.life.advance(self.random)
        if removed:
            del self._bolts[identity]
            await self._refresh(world)
            return
        self.queue.set(bolt, self.clock() + 1 / _TICK_RATE)
        if first or relight:
            difficulty = 2 if self.vitals is None else self.vitals.difficulty
            await self._terrain(bolt, first, relight or difficulty >= 2)
        if self._world(world) and bolt.life.life >= 0 and not bolt.visual_only:
            await self._damage(bolt)

    def _remove_world(self, world):
        if self._storms.pop(world, None) is not None:
            self.queue.discard(world)
        self._forget_chunk(world, None)
        for identity, bolt in tuple(self._bolts.items()):
            if bolt.world is world:
                del self._bolts[identity]
                self.queue.discard(bolt)

    async def step(self):
        """Drive one bounded batch of due lightning work."""
        return await self.queue.step()

    async def close(self):
        self._active = False
        if not self.queue.active:
            return
        await self.queue.close()
        self._bolts.clear()
        self._storms.clear()
        self._rods.clear()
        self._rod_count = 0
        pending, self._pulses = self._pulses, {}
        for key, expected in pending.items():
            context = self._power_off(key, expected)
            if context is not None and not self.server._closing:
                await self._publish_blocks(context)
        try:
            for player in tuple(self._seen):
                await self._sync(player)
        finally:
            self._seen.clear()
