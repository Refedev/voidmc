"""Protocol runtime. Instances and gameplay modules are supplied by application code."""
from __future__ import annotations

import asyncio
import itertools
import socket
import time
from types import MappingProxyType

from .cache import ByteCache
from .config import ServerConfig
from .connection import Connection
from .events import EventBus, ServerDistancesChangedEvent
from .log import get_logger
from .modules import ModuleContext
from .protocol.packet_ids import MINECRAFT_VERSION, PROTOCOL_VERSION
from .registry import RegistryManager
from .workers import ServerWorkers
from .world import ChunkEncoder, Instance

log = get_logger("server")


class Server:
    def __init__(self, cfg: ServerConfig | None = None) -> None:
        self.cfg = cfg if cfg is not None else ServerConfig()
        self.registries = RegistryManager(self.cfg.data_dir)
        self.events = EventBus()
        self.instances: dict[str, Instance] = {}
        self.default_instance: Instance | None = None
        self.connections: dict[int, Connection] = {}
        self._encoders: dict[tuple[str, str], ChunkEncoder] = {}
        self._entity_ids = itertools.count(1)
        self._level_ids = itertools.count(1)
        self._tasks: set[asyncio.Task] = set()
        self._modules: list[ModuleContext] = []
        self._listener: asyncio.Server | None = None
        self._closing = False
        self._stopped = asyncio.Event()
        self._age_anchor=None;self._age_frozen=0
        self.frame_cache = ByteCache(self.cfg.frame_cache_bytes, self.cfg.frame_cache_entries)
        self.workers = ServerWorkers(self.cfg)

    def create_instance(self, name: str, generator=None, *, dimension="minecraft:overworld",
                        biome="minecraft:plains", spawn=(0.5, 64.0, 0.5), game_mode=1) -> Instance:
        if not name or name in self.instances:
            raise ValueError("instance name must be nonempty and unique")
        key = (dimension, biome)
        encoder = self._encoders.get(key)
        if encoder is None:
            encoder = self._encoders[key] = ChunkEncoder(self.registries, *key)
        level_name = dimension
        if any(existing.level_name == dimension for existing in self.instances.values()):
            level_name = f"voidmc:instance/{next(self._level_ids)}"
        instance = Instance(self, name, encoder, generator, spawn, game_mode, level_name=level_name)
        self.instances[name] = instance
        return instance

    def remove_instance(self, instance: Instance) -> None:
        if self.instances.get(instance.name) is not instance:
            raise ValueError("instance does not belong to this server")
        if instance.players:
            raise ValueError("cannot remove an instance containing players")
        if instance.lighting is not None:
            instance.lighting.detach(instance)
        if self.default_instance is instance:
            self.default_instance = None
        instance.reset_blocks()
        del self.instances[instance.name]
        used = {i.encoder for i in self.instances.values()}
        self._encoders = {key: encoder for key, encoder in self._encoders.items() if encoder in used}
        for _, callback in getattr(self, '_instance_removal_observers', ()):
            try:
                callback(instance)
            except Exception:
                log.exception('Instance removal observer failed')

    def observe_instance_removals(self, callback):
        """Run a synchronous cleanup callback after an instance is removed."""
        if not callable(callback):
            raise ValueError('instance removal callback must be callable')
        entry = object(), callback
        self._instance_removal_observers = getattr(self, '_instance_removal_observers', ()) + (entry,)

        def remove():
            observers = tuple(row for row in getattr(self, '_instance_removal_observers', ()) if row is not entry)
            if observers:
                self._instance_removal_observers = observers
            elif hasattr(self, '_instance_removal_observers'):
                del self._instance_removal_observers

        return remove

    def observe_block_commits(self, callback, *, previous=False):
        """Observe (x,y,z,state) commits, with old state before state when requested."""
        if not callable(callback):
            raise ValueError('block commit callback must be callable')
        entry = object(), callback, previous
        self._block_commit_observers = getattr(self, '_block_commit_observers', ()) + (entry,)
        if previous:
            self._block_history_observers = getattr(self, '_block_history_observers', 0) + 1

        def remove():
            remaining = tuple(row for row in getattr(self, '_block_commit_observers', ()) if row is not entry)
            if len(remaining) == len(getattr(self, '_block_commit_observers', ())):
                return
            if remaining:
                self._block_commit_observers = remaining
            elif hasattr(self, '_block_commit_observers'):
                del self._block_commit_observers
            if previous:
                self._block_history_observers -= 1
                if not self._block_history_observers:
                    del self._block_history_observers

        return remove

    def observe_chunk_invalidations(self, callback):
        """Observe invalidated chunk snapshots, including biome-only edits."""
        if not callable(callback):
            raise ValueError('chunk invalidation callback must be callable')
        entry = object(), callback
        self._chunk_invalidation_observers = getattr(self, '_chunk_invalidation_observers', ()) + (entry,)

        def remove():
            rows = tuple(row for row in getattr(self, '_chunk_invalidation_observers', ()) if row is not entry)
            if rows:
                self._chunk_invalidation_observers = rows
            elif hasattr(self, '_chunk_invalidation_observers'):
                del self._chunk_invalidation_observers

        return remove

    def _notify_chunk_invalidation(self, instance, cx, cz):
        for _, callback in self._chunk_invalidation_observers:
            try:
                callback(instance, cx, cz)
            except Exception:
                log.exception('Chunk invalidation observer failed')

    def provide_block_entities(self, provider, *, section_data=False):
        """Register chunk and point providers. Pass section_data to receive the actual encoded chunk."""
        if not all(callable(getattr(provider, name, None)) for name in ('chunk_block_entities', 'block_entity_at')):
            raise TypeError('invalid block entity provider')
        sources = getattr(self, '_block_entity_sources', ())
        if any(source is provider for source, _ in sources):
            raise ValueError('block entity provider is already installed')
        entry = provider, section_data
        self._block_entity_sources = (*sources, entry)

        def remove():
            sources = getattr(self, '_block_entity_sources', ())
            if entry in sources:
                remaining = tuple(row for row in sources if row is not entry)
                if remaining:
                    self._block_entity_sources = remaining
                else:
                    del self._block_entity_sources

        return remove

    def _notify_block_commits(self, instance, changes, reset=None, *, previous=None):
        history = None
        for _, callback, wants_history in getattr(self, '_block_commit_observers', ()):
            try:
                if changes is not None and wants_history:
                    if history is None:
                        history = tuple((x, y, z, previous[x, y, z], state) for x, y, z, state in changes)
                    callback(instance, history, reset)
                else:
                    callback(instance, changes, reset)
            except Exception:
                log.exception('Block commit observer failed')

    def install(self, module) -> ModuleContext:
        """Call module.setup(context); subscriptions are scoped to this handle."""
        context = ModuleContext(self)
        self._modules.append(context)
        try:
            module.setup(context)
        except BaseException:
            context._rollback()
            raise
        return context

    def service(self, key, default=None):
        """Return an installed optional service or default without allocating on bare Server."""
        return getattr(self, "_services", {}).get(key, default)

    def require_service(self, key):
        """Return an installed optional service or raise LookupError."""
        services = getattr(self, "_services", None)
        if services is None or key not in services:
            raise LookupError(f"service {key!r} is not installed")
        return services[key]

    def has_service(self, key) -> bool:
        return key in getattr(self, "_services", ())

    @property
    def services(self):
        return MappingProxyType(getattr(self, "_services", {}))

    def next_entity_id(self) -> int:
        return next(self._entity_ids)

    @property
    def game_time(self):
        """Projected running time in20Hz ticks; no periodic task is allocated."""
        return self._age_frozen if self._age_anchor is None else max(0,int((time.monotonic()-self._age_anchor)*20))

    def online_players(self) -> int:
        return sum(c.play_joined for c in self.connections.values() if not c.closing)

    def authenticated_players(self) -> int:
        return sum(c.username is not None for c in self.connections.values() if not c.closing)

    async def broadcast_message(self, text: str, color: str | None = None) -> None:
        """Explicit server-wide message. Gameplay modules usually use instance broadcasts."""
        for instance in tuple(self.instances.values()):
            await instance.broadcast_message(text, color)

    async def set_view_distance(self, distance: int) -> None:
        """Update server view distance (2..32) and stream updates to connected players."""
        if type(distance) is not int or not 2 <= distance <= 32:
            raise ValueError("view_distance must be an integer in 2..32")
        if distance != self.cfg.view_distance:
            self.cfg.view_distance = distance
            await self._publish_distances(view=True)

    async def set_simulation_distance(self, distance: int) -> None:
        """Update server simulation distance (1..32) and notify connected players."""
        if type(distance) is not int or not 1 <= distance <= 32:
            raise ValueError("simulation_distance must be an integer in 1..32")
        if distance != self.cfg.simulation_distance:
            self.cfg.simulation_distance = distance
            await self._publish_distances(view=False)

    async def _publish_distances(self, *, view):
        from .protocol.packets.protocol_extra import SimulationDistance, UpdateViewDistance
        cfg = self.cfg
        if self.events.has(ServerDistancesChangedEvent):
            await self.events.emit(ServerDistancesChangedEvent(cfg.view_distance, cfg.simulation_distance))

        def current():
            # Read the latest limit under each send lock. Another change may
            # have happened while writing to an earlier player.
            return UpdateViewDistance(cfg.view_distance) if view else SimulationDistance(cfg.simulation_distance)

        for conn in tuple(self.connections.values()):
            if conn.closing or not conn.play_joined:
                continue
            try:
                await conn._send_current(current)
                if view and conn.play_joined and not conn.closing:
                    await conn.play._update_chunks()
            except (ConnectionError, OSError, asyncio.TimeoutError):
                await conn.close()

    async def _on_client(self, reader, writer) -> None:
        if self._closing:
            writer.close()
            await writer.wait_closed()
            return
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        task = asyncio.current_task()
        self._tasks.add(task)
        conn = Connection(self, reader, writer)
        self.connections[conn.id] = conn
        try:
            await conn.run()
        finally:
            self.connections.pop(conn.id, None)
            self._tasks.discard(task)

    async def start(self) -> asyncio.Server:
        if self._listener is not None or self._stopped.is_set():
            raise RuntimeError("server has already started")
        self._listener = await asyncio.start_server(self._on_client, self.cfg.host, self.cfg.port)
        self._age_anchor=time.monotonic()
        layout = self.workers.layout
        log.info(
            "Minecraft %s (protocol %d), listening: %s | view=%d sim=%d | cores=%d/%d (chunks=%d[%s], net=%d, phys=%d)",
            MINECRAFT_VERSION, PROTOCOL_VERSION,
            [s.getsockname() for s in self._listener.sockets],
            self.cfg.view_distance, self.cfg.simulation_distance,
            layout.cores, layout.cpu_count,
            layout.chunk_workers, layout.chunk_backend,
            layout.network_workers, layout.physics_workers,
        )
        return self._listener

    async def wait_closed(self) -> None:
        """Wait until shutdown finishes, including module and worker cleanup."""
        await self._stopped.wait()

    async def run(self) -> None:
        await self.start()
        try:
            await self.wait_closed()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._stopped.is_set():
            return
        if self._closing:
            await self._stopped.wait()
            return
        self._closing = True
        self._age_frozen=self.game_time;self._age_anchor=None
        listener, self._listener = self._listener, None
        if listener:
            listener.close()
        await asyncio.gather(*(c.disconnect("Sunucu kapanıyor") for c in tuple(self.connections.values())),
                             return_exceptions=True)
        # Python 3.12 wait_closed() also waits for accepted transports: close players first.
        if listener:
            await listener.wait_closed()
        tasks = tuple(t for t in self._tasks if t is not asyncio.current_task())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for context in tuple(self._modules):
            await context.aclose()
        self.frame_cache.clear()
        for instance in self.instances.values():
            instance.cache.clear()
        await self.workers.aclose()
        self._stopped.set()
