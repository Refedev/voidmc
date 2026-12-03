"""Optional, bounded creature packs using 26.1 biome and placement data."""
import asyncio
from contextvars import ContextVar
import math
import random

from ..events import EntityDeathEvent, GameRulesChangedEvent, NaturalSpawnEvent, PlayerLeaveEvent, PlayerViewEvent, PlayerWorldResetEvent
from ..gamerules import world_game_rule
from ..log import get_logger
from ..world.item_physics import ItemPhysics
from ..world.lighting import CooperativeWork
from ..world.passive_spawning import passive_spawn_data
from .entities import living_entity_types
from .farm_animals import farm_data


_SPAWNING = ContextVar('passive_spawning', default=None)
_DIMENSIONS = frozenset(('minecraft:overworld', 'minecraft:overworld_caves'))
_COOLDOWN_EVENTS = (PlayerLeaveEvent, PlayerWorldResetEvent)


class PassiveSpawningModule:
    """Populate player-visible land with sheep, pigs, cows, chickens and mooshrooms.

    An application-sized population persists across player disconnects. It uses
    one lazy worker while there is space and a player has ACKed their chunk.
    Supported packs and placement predicates come from the target version.
    """

    def __init__(self, entities, lighting, *instances, products=None, activate=None,
                 max_entities=16, max_per_instance=None, max_pending=4, groups=3,
                 radius=64, interval=2., work_ms=3., auto_tick=True, random_source=None):
        for name, value, low, high in (
            ('max_entities', max_entities, 0, 256),
            ('max_pending', max_pending, 1, 64), ('groups', groups, 1, 32), ('radius', radius, 25, 128),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(name + ' outside limits')
        if max_per_instance is not None and (type(max_per_instance) is not int or not 0 <= max_per_instance <= 256):
            raise ValueError('max_per_instance outside limits')
        if not math.isfinite(interval) or not .1 <= interval <= 60:
            raise ValueError('interval must be .1..60')
        if not math.isfinite(work_ms) or not .1 <= work_ms <= 20:
            raise ValueError('work_ms must be .1..20')
        if activate is not None and not callable(activate):
            raise ValueError('activate must be a synchronous callback')
        self.entities, self.lighting, self.products = entities, lighting, products
        self.activate = activate
        self.max_entities, self.max_per_instance, self.max_pending = max_entities, max_per_instance, max_pending
        self.groups, self.radius, self.interval, self.work_ms = groups, radius, interval, work_ms
        self.auto_tick = bool(auto_tick)
        self.random = random_source if random_source is not None else random.Random()
        self._requested = instances
        self._selected = set()
        self._owned = set()
        self._reserved = {}
        self._pending = 0
        self._active = self._ticking = False
        self._worker = self._context = None
        self._epoch = 0
        self._wake = asyncio.Event()
        self.worker_error = None

    def setup(self, context):
        providers = (self.entities, self.lighting)
        if self.products is not None:
            if self.products.entities is not self.entities:
                raise ValueError('matching animal products provider required')
            providers += (self.products,)
        if self._context is not None or any(not p._active or p._context is None or p._context._closed
                                           or p._context.server is not context.server for p in providers):
            raise ValueError('install matching creature providers first')
        if getattr(self.entities, '_passive_spawner', None) is not None:
            raise ValueError('creature spawning is already installed')
        choices = self._requested or tuple(w for w in context.server.instances.values()
                                          if w.encoder.dimension in _DIMENSIONS and w.lighting is self.lighting)
        worlds = tuple(context.server.instances[world] if isinstance(world, str) else world for world in choices)
        if len(worlds) > 64 or any(not self._supported_world(world, context.server) for world in worlds):
            raise ValueError('select up to 64 current light-enabled Overworld instances')
        self._selected.update(world.name for world in worlds)
        # Keep only names after setup so a removed world's chunks may be freed.
        self._requested = ()
        self.data = passive_spawn_data()
        if self.max_per_instance is None:
            self.max_per_instance = self.data.category_cap
        self._collision = None
        self._kinds = living_entity_types()
        self._species = farm_data()['species']
        self._active = True
        self._context = context
        self.entities._passive_spawner = self
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        for provider in providers:
            context.add_cleanup(provider._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.add_cleanup(context.server.observe_instance_removals(self._on_instance_removed))
        context.on(EntityDeathEvent, lambda event: self._forget(event.entity))
        context.on(PlayerViewEvent, self._on_view)
        context.on(GameRulesChangedEvent, self._on_rules)
        for event in _COOLDOWN_EVENTS:
            context.on(event, self._on_departure)
        self._ensure_worker()

    def attach(self, world):
        """Include an additional instance after its lighting provider is attached."""
        if not self._active or not self._supported_world(world, self.entities.server):
            raise ValueError('current light-enabled Overworld instance required')
        if world.name not in self._selected and len(self._selected) >= 64:
            raise MemoryError('creature instance limit reached')
        self._selected.add(world.name)
        self._ensure_worker()

    def _supported_world(self, world, server):
        return (world is not None and server.instances.get(world.name) is world
                and world.encoder.dimension in _DIMENSIONS and world.lighting is self.lighting)

    def _world(self, world):
        return (self._active and self.entities._active and self.lighting._active
                and self._supported_world(world, self.entities.server) and world.name in self._selected
                and world_game_rule(world, 'spawn_mobs', True))

    def _player(self, player):
        return (player.game_mode in (0, 1, 2) and player.can_interact and self._world(player.instance)
                and player in player.instance.players)

    def _capacity(self, world=None, *, reserved=False):
        held = int(reserved)
        if len(self._owned) + self._pending - held >= self.max_entities:
            return False
        if len(self.entities._entities) >= self.entities.max_entities:
            return False
        if world is None:
            return self.max_per_instance > 0
        count = self._reserved.get(world.name, 0) - held
        for entity in self.entities._entities.values():
            if entity.instance is world and not entity.dead and entity.kind.name in self.data.category_members:
                count += 1
                if count >= self.max_per_instance:
                    return False
        return count < self.max_per_instance

    def _players(self):
        if not self._active or not self._capacity():
            return ()
        players = []
        for name in self._selected:
            world = self.entities.server.instances.get(name)
            if not self._world(world) or not world.players or not self._capacity(world):
                continue
            for player in world.players:
                x, _, z = player.position
                if self._player(player) and player.has_chunk(math.floor(x)//16, math.floor(z)//16):
                    players.append(player)
        return players

    def _biome(self, world, position):
        biome_id = world.get_biome(*position)
        for name, identity in world.encoder.biome_ids.items():
            if identity == biome_id:
                return self.data.biomes.get(name)
        return None

    def _position_in_view(self, player, position):
        x, y, z = position
        encoder = player.instance.encoder
        return (abs(x) < 29999999 and abs(z) < 29999999 and
                encoder.min_y < y < encoder.min_y + encoder.height - 1 and player.has_chunk(x//16, z//16))

    def _distance_ok(self, world, point):
        nearest = math.inf
        for peer in world.players:
            if peer.game_mode == 3 or peer.connection.closing or not peer.connection.play_joined:
                continue
            distance = sum((a-b)**2 for a, b in zip(point, peer.position))
            if distance <= 24**2:
                return False
            nearest = min(nearest, distance)
        if nearest > self.data.distance**2:
            return False
        world_spawn = (math.floor(v)+.5 for v in world.spawn)
        return sum((a-b)**2 for a, b in zip(point, world_spawn)) >= 24**2

    def _place(self, player, position, kind, point):
        if not self._player(player) or not self._position_in_view(player, position):
            return False
        world = player.instance
        if not self._capacity(world, reserved=True) or not self._distance_ok(world, point):
            return False
        x, y, z = position
        if world.get_block(x, y-1, z) not in self.data.floor[kind]:
            return False
        if not self.data.open(world.get_block(x, y, z)) or not self.data.open(world.get_block(x, y+1, z)):
            return False
        dimensions = self._kinds[kind]
        radius = dimensions.width / 2
        a, _, b = point
        body = (a-radius, y, b-radius, a+radius, y+dimensions.height, b+radius)
        if self._collision is None:
            self._collision = ItemPhysics()
        if not self._collision.clear(world, body, {}):
            return False
        for entity in self.entities._entities.values():
            if entity.dead or entity.instance is not world:
                continue
            ex, ey, ez = entity.position
            r = entity.width / 2
            if self._collision.overlaps(body, (ex-r, ey, ez-r, ex+r, ey+entity.height, ez+r)):
                return False
        return True

    async def try_spawn(self, player, position):
        """Try one integer feet position. Species is drawn from its complete biome pool."""
        if (not isinstance(position, (tuple, list)) or len(position) != 3
                or any(type(value) is not int for value in position) or not self._player(player)):
            return None
        position = tuple(position)
        if not self._capacity(player.instance) or not self._position_in_view(player, position):
            return None
        biome = self._biome(player.instance, position)
        pack = biome.choose(self.random) if biome is not None else None
        return await self._spawn(player, position, pack) if pack is not None else None

    async def _spawn(self, player, position, pack):
        if not self._player(player) or self._pending >= self.max_pending:
            return None
        world = player.instance
        if not self._capacity(world):
            return None
        epoch, encoder = self._epoch, world.encoder
        self._pending += 1
        self._reserved[world.name] = self._reserved.get(world.name, 0) + 1
        token = _SPAWNING.set(self)
        try:
            x, y, z = position
            point = x+.5, float(y), z+.5
            kind = pack.kind
            if not self._place(player, position, kind, point):
                return None
            biome = self._biome(world, position)
            if biome is None or not biome.allows(pack):
                return None
            revision = self.lighting.revision
            try:
                light = await self.lighting.levels(world, *position)
            except MemoryError:
                return None
            except RuntimeError:
                if not self._world(world):
                    return None
                raise
            if max(light) < self.data.min_light:
                return None

            def valid():
                return (epoch == self._epoch and player.instance is world and world.encoder is encoder
                        and self.lighting.revision == revision and self._place(player, position, kind, point)
                        and self._biome(world, position) is biome)

            if not valid():
                return None
            if world.server.events.has(NaturalSpawnEvent):
                event = await world.server.events.emit(NaturalSpawnEvent(world, position, kind, player))
                if event.cancelled or (event.instance, event.position, event.kind, event.player) != (world, position, kind, player):
                    return None
                if not valid():
                    return None
            return await self._commit(world, point, kind, biome.climate)
        finally:
            _SPAWNING.reset(token)
            if epoch == self._epoch:
                self._pending -= 1
                remaining = self._reserved[world.name] - 1
                if remaining:
                    self._reserved[world.name] = remaining
                else:
                    self._reserved.pop(world.name)
                    if not self._reserved:
                        self._reserved.clear()

    async def _commit(self, world, point, kind, climate):
        entity = self.entities.create(world, kind, point, max_health=self._species[kind]['health'],
                                      rotation=(self.random.random() * 360., 0.))
        try:
            if self.products is not None and kind == 'sheep':
                self.products._set_local(entity, self.data.sheep_color(climate, self.random))
            elif kind != 'sheep':
                variants = getattr(self.entities, '_farm_variants', None)
                if variants is not None:
                    variants.initialize(entity)
            if self.activate is not None:
                self.activate(entity)
        except MemoryError:
            self.entities._retire(entity)
            return None
        except BaseException:
            self.entities._retire(entity)
            raise
        if not self.entities.contains(entity):
            return None
        self._owned.add(entity)
        await self.entities.refresh(instance=world)
        return entity

    def _surface(self, player, x, z):
        if (not self._player(player) or abs(x) >= 29999999 or abs(z) >= 29999999
                or not player.has_chunk(x//16, z//16)):
            return None
        chunk = player.instance._read_blocks(x//16, z//16)
        lx, lz = x%16, z%16
        heights = self.lighting.data.heights
        # Bit 4 of the light data is MOTION_BLOCKING_NO_LEAVES. Read the
        # existing packed snapshot only for candidate columns.
        for y in range(chunk.get_height(lx, lz)-1, chunk.min_y-1, -1):
            if heights[chunk.get_block(lx, y, lz)] & 4:
                position = x, y+1, z
                return position if self._position_in_view(player, position) else None
        return None

    async def tick(self):
        """Run at most groups × 8 candidate checks, with one selected type per pack."""
        if not self._active or self._ticking:
            return 0
        self._ticking = True
        spawned = 0
        try:
            work = CooperativeWork(self.work_ms)
            players = self._players()
            for _ in range(self.groups):
                if not players or not self._active or not self._capacity():
                    break
                player = self.random.choice(players)
                if not self._player(player) or not self._capacity(player.instance):
                    continue
                world = player.instance
                x = math.floor(player.position[0]) + self.random.randint(-self.radius, self.radius)
                z = math.floor(player.position[2]) + self.random.randint(-self.radius, self.radius)
                anchor = self._surface(player, x, z)
                biome = self._biome(world, anchor) if anchor is not None else None
                pack = biome.choose(self.random) if biome is not None else None
                if pack is not None:
                    spawned += await self._pack(player, world, anchor, pack, work)
                await work.pause()
            return spawned
        finally:
            self._ticking = False

    async def _pack(self, player, world, anchor, pack, work):
        remaining = self.random.randint(pack.minimum, pack.maximum)
        spawned = 0
        x, _, z = anchor
        position = anchor
        for attempt in range(8):
            if not self._active or player.instance is not world or not self._capacity(world):
                break
            if attempt:
                x += self.random.randint(-5, 5)
                z += self.random.randint(-5, 5)
                position = self._surface(player, x, z)
            if position is not None and await self._spawn(player, position, pack) is not None:
                spawned += 1
                if spawned == remaining:
                    break
            await work.pause()
        return spawned

    def _on_view(self, event):
        if self._worker is None and self._player(event.player):
            self._ensure_worker()

    def _on_departure(self, event):
        self._wake.set()

    def _on_rules(self, event):
        if event.instance.name in self._selected and 'spawn_mobs' in event.names:
            self._wake.set()
            self._ensure_worker()

    def _on_instance_removed(self, world):
        self._selected.discard(world.name)
        for entity in tuple(self._owned):
            if entity.instance is world:
                self.entities._retire(entity)
        self._wake.set()

    def _forget(self, entity):
        self._owned.discard(entity)
        self._ensure_worker()

    def _ensure_worker(self):
        if not self.auto_tick or self._worker is not None or self.worker_error or not self._players():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name='passive-spawning')
        self._worker.add_done_callback(self._finished)

    def _finished(self, task):
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = 'CancelledError: creature spawning cancelled'

    async def _run(self):
        try:
            while self._players():
                await self.tick()
                if not self._players():
                    break
                try:
                    await asyncio.wait_for(self._wake.wait(), self.interval)
                except asyncio.TimeoutError:
                    pass
                finally:
                    self._wake.clear()
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = 'CancelledError: creature spawning cancelled'
            raise
        except Exception as error:
            self.worker_error = f'{type(error).__name__}: {error}'
            get_logger('passive_spawning').exception('Creature spawning stopped; use resume() after repair')
        finally:
            self._worker = None

    def resume(self):
        self.worker_error = None
        self._ensure_worker()

    def _release(self):
        self._active = False
        if getattr(self.entities, '_passive_spawner', None) is self:
            del self.entities._passive_spawner

    async def close(self):
        self._release()
        self._epoch += 1
        worker = self._worker
        sender = self.entities._sending.get(asyncio.current_task())
        if worker is not None and worker is not asyncio.current_task() and _SPAWNING.get() is not self and sender is None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        if sender is not None:
            self.entities._viewers.pop(sender, None)
            await sender.connection.close()
        worlds = set()
        for entity in tuple(self._owned):
            if self.entities._retire(entity):
                worlds.add(entity.instance)
        self._owned.clear()
        self._reserved.clear()
        self._pending = 0
        self._selected.clear()
        for world in worlds:
            await self.entities.refresh(instance=world)
