"""Optional, bounded first-send lighting and coalesced live relighting."""
import asyncio
from collections import OrderedDict
from contextvars import ContextVar
import copy
from dataclasses import dataclass
import math
import time

from ..cache import ByteCache
from ..events import BlocksChangedEvent, PlayerViewEvent, PlayerLeaveEvent, PlayerWorldResetEvent
from ..log import get_logger
from ..protocol.packets.light import LightUpdate
from ..world.light_data import light_data
from ..world.lighting import CooperativeWork, LightEngine, LitChunk, prepare_chunk, sample_light

_WRITER = ContextVar('light_writer', default=None)
log = get_logger('lighting')


def _error_summary(error):
    # A shared exception sent through a Future acquires caller tracebacks too.
    # Keep a separate diagnosis which cannot pin a failed builder's buffers.
    try:
        return type(error)(str(error))
    except Exception:
        return RuntimeError(f'{type(error).__name__}: {error}')


class _StaleBuild(Exception):
    pass


class _AbandonedBuild(Exception):
    pass


@dataclass(slots=True)
class _Job:
    key: tuple
    future: object = None
    waiters: int = 0
    publish: bool = False
    dirty: bool = False


class LightingModule:
    """One cooperative builder, fixed-capacity requests/caches and no idle tick.

    Pass selected instances, or attach the server's existing instances at setup.
    Later instances require attach(). Raw storage edits invalidate future sends;
    notify(instance, positions) explicitly requests live relighting.
    """
    def __init__(self, *instances, max_instances=64, max_pending=64, max_waiters=256,
                 max_dirty=2048, cache_bytes=8*1024*1024, cache_entries=512,
                 prepared_bytes=8*1024*1024, prepared_entries=512, max_cells=2_000_000,
                 work_ms=3., coalesce_delay=.05, clock=time.monotonic):
        for name, value, minimum, maximum in (
            ('max_instances', max_instances, 1, 4096), ('max_pending', max_pending, 1, 4096),
            ('max_waiters', max_waiters, 1, 65536), ('max_dirty', max_dirty, 1, 131072),
            ('cache_bytes', cache_bytes, 0, 1 << 30), ('cache_entries', cache_entries, 0, 65536),
            ('prepared_bytes', prepared_bytes, 0, 1 << 30), ('prepared_entries', prepared_entries, 0, 65536),
            ('max_cells', max_cells, 4096, 8_000_000)):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError('invalid ' + name)
        if not math.isfinite(work_ms) or not 0 < work_ms <= 20:
            raise ValueError('work_ms must be in(0,20]')
        if not math.isfinite(coalesce_delay) or not 0 <= coalesce_delay <= 1:
            raise ValueError('coalesce_delay must be in[0,1]')
        self._requested = instances
        self.max_instances, self.max_pending, self.max_waiters = max_instances, max_pending, max_waiters
        self.max_dirty, self.max_cells = max_dirty, max_cells
        self.work_ms, self.coalesce_delay, self.clock = work_ms, coalesce_delay, clock
        self.cache = ByteCache(cache_bytes, cache_entries)
        self.prepared = ByteCache(prepared_bytes, prepared_entries)
        self._instances = set()
        self._pending = OrderedDict()
        self._parallel_inflight = {}
        self._dirty = OrderedDict()
        self._resync = {}
        self._resync_required = set()
        self._waiters = 0
        self._worker = self._current = None
        self._wake = asyncio.Event()
        self._active = False
        self.server = self._context = self.data = self.engine = None
        self.worker_error = None
        self.revision = 0

    def setup(self, context):
        if self._active or getattr(context.server, '_lighting_handle', None) is not None:
            raise ValueError('only one lighting service may be installed per server')
        self.data = light_data()
        self.engine = LightEngine(self.data, max_cells=self.max_cells)
        self.server, self._context, self._active = context.server, context, True
        self.server._lighting_handle = context
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        selected = []
        for selection in self._requested or tuple(self.server.instances.values()):
            instance = self.server.instances[selection] if isinstance(selection, str) else selection
            self.attach(instance)
            selected.append(instance.name)
        self._requested = tuple(selected)
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(PlayerViewEvent, self.on_view)
        context.on(PlayerLeaveEvent, self.on_view)
        context.on(PlayerWorldResetEvent, self.on_view)

    def _release(self):
        self._active = False
        for instance in tuple(self._instances):
            self.detach(instance)
        if self.server is not None and getattr(self.server, '_lighting_handle', None) is self._context:
            del self.server._lighting_handle
        self.server = self._context = None

    def attach(self, instance):
        if not self._active or self.server.instances.get(instance.name) is not instance:
            raise ValueError('attach requires an installed service and a current instance')
        if instance.lighting is self:
            return
        if instance.lighting is not None:
            raise ValueError('instance already has a lighting provider')
        if len(self._instances) >= self.max_instances:
            raise MemoryError('lighting instance limit reached')
        self._instances.add(instance)
        instance.lighting = self

    def detach(self, instance):
        if instance.lighting is self:
            instance.lighting = None
        self._instances.discard(instance)
        for key, job in tuple(self._pending.items()):
            if key[0] is instance:
                self._pending.pop(key)
                self._fail(job, RuntimeError('lighting instance detached'))
        for key, fut in tuple(self._parallel_inflight.items()):
            if key[0] is instance:
                self._parallel_inflight.pop(key, None)
                if not fut.done():
                    fut.set_exception(RuntimeError('lighting instance detached'))
        for key in tuple(self._dirty):
            if key[0] is instance:
                self._dirty.pop(key)
        self._resync.pop(instance, None)
        self._resync_required.discard(instance)
        self.cache.clear()
        self.prepared.clear()
        if self._current is not None and self._current.key[0] is instance:
            self._current.dirty = True
        self._wake.set()

    @property
    def pending_count(self):
        return len(self._pending)

    @property
    def dirty_count(self):
        return len(self._dirty)

    def invalidate(self, instance, cx=None, cz=None):
        """Synchronous invalidation, including a neighboring result's halo."""
        self.revision += 1
        if cx is None:
            self.cache.clear()
            self.prepared.clear()
        else:
            self.prepared.discard((instance, cx, cz))
            for x in range(cx-1, cx+2):
                for z in range(cz-1, cz+2):
                    self.cache.discard((instance, x, z))
        job = self._current
        if job is not None and job.key[0] is instance and (cx is None or
                abs(job.key[1]-cx) <= 1 and abs(job.key[2]-cz) <= 1):
            job.dirty = True

    def cached(self, instance, cx, cz):
        return self.cache.get((instance, cx, cz))

    async def levels(self,instance,x,y,z):
        """Raw sky/block light0..15; time/weather darkening is a separate policy."""
        if any(type(v) is not int for v in (x,y,z)) or not instance.encoder.min_y<=y<instance.encoder.min_y+instance.encoder.height:
            raise ValueError('integer coordinates inside dimension required')
        packet=await self.chunk(instance,x//16,z//16)
        return sample_light(packet.light_data,x,y,z,min_y=instance.encoder.min_y,height=instance.encoder.height)

    @staticmethod
    def _future():
        future = asyncio.get_running_loop().create_future()
        future.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return future

    @staticmethod
    def _fail(job, exception):
        if job.future is not None and not job.future.done():
            job.future.set_exception(exception)

    async def chunk(self, instance, cx, cz):
        if type(cx) is not int or type(cz) is not int:
            raise ValueError('integer chunk coordinates required')
        if not self._active or instance.lighting is not self:
            raise RuntimeError('lighting service is unavailable')
        if self.worker_error is not None:
            raise RuntimeError('lighting worker stopped; inspect worker_error and call resume()') from self.worker_error
        result = self.cached(instance, cx, cz)
        if result is not None:
            return result.packet(cx, cz)
        if self._waiters >= self.max_waiters:
            raise MemoryError('lighting waiter limit reached')
        key = (instance, cx, cz)
        job = self._pending.get(key)
        if job is None:
            if len(self._pending) >= self.max_pending:
                raise MemoryError('lighting request queue is full')
            job = self._pending[key] = _Job(key)
        if job.future is None:
            job.future = self._future()
        job.waiters += 1
        self._waiters += 1
        self._ensure_worker()
        try:
            result = await asyncio.shield(job.future)
            return result.packet(cx, cz)
        finally:
            job.waiters -= 1
            self._waiters -= 1
            if not job.waiters and not job.publish and self._pending.get(key) is job:
                if self._current is not job:
                    self._pending.pop(key)
                    if job.future is not None and not job.future.done():
                        job.future.cancel()
                self._wake.set()

    async def chunks(self, instance, coords):
        """Build a batch of lit chunks, using multi-core workers for unmodified halos."""
        coord_list = [(cx, cz) for cx, cz in coords]
        if not coord_list:
            return []
        for cx, cz in coord_list:
            if type(cx) is not int or type(cz) is not int:
                raise ValueError('integer chunk coordinates required')
        if not self._active or instance.lighting is not self:
            raise RuntimeError('lighting service is unavailable')
        if self.worker_error is not None:
            raise RuntimeError('lighting worker stopped; inspect worker_error and call resume()') from self.worker_error

        # A cached chunk can be edited while a neighbour is still building.
        # Refresh once on concurrent edits, including changes in its light halo.
        revision = instance._edit_revision
        packets = await self._build_batch(instance, coord_list)
        if revision != instance._edit_revision:
            refreshed = {}
            for pos in coord_list:
                if pos not in refreshed:
                    refreshed[pos] = await self.chunk(instance, *pos)
            return [refreshed[pos] for pos in coord_list]
        return packets

    async def _neighbors(self, instance, spec, coords, revision):
        from ..workers import halo_coords
        # Only unmodified halos get here. Reuse the module's bounded cache
        # across worker interpreters, consecutive batches and live relighting.
        prepared = {}
        missing = []
        for pos in dict.fromkeys(pos for center in coords for pos in halo_coords(*center)):
            entry = self.prepared.get((instance, *pos))
            if entry is None:
                missing.append(pos)
            else:
                prepared[pos] = entry
        if missing:
            groups = await self.server.workers.prepare_neighbors(spec, missing, self.max_cells)
            valid = self._active and instance.lighting is self and self.revision == revision
            for group in groups:
                for x, z, entry in group:
                    prepared[x, z] = entry
                    if valid:
                        self.prepared.put((instance, x, z), entry, entry.byte_size)
        return prepared

    async def _build_batch(self, instance, coord_list):
        workers = self.server.workers
        spec = None
        if workers.chunk_enabled:
            from ..workers import generator_spec
            spec = generator_spec(instance)
        if spec is None:
            return [await self.chunk(instance, cx, cz) for cx, cz in coord_list]

        results = {}
        await_futures = {}
        owned = {}
        to_run = []
        fallback = []
        seen = set()
        modified = instance._modified
        for cx, cz in coord_list:
            pos = (cx, cz)
            if pos in seen:
                continue
            seen.add(pos)
            hit = self.cached(instance, cx, cz)
            if hit is not None:
                results[pos] = hit
                continue
            key = (instance, cx, cz)
            inflight = self._parallel_inflight.get(key)
            if inflight is not None:
                await_futures[pos] = (self.revision, inflight)
                continue
            if key in self._pending:
                fallback.append(pos)
                continue
            if modified and any(
                (x, z) in modified
                for x in (cx - 1, cx, cx + 1)
                for z in (cz - 1, cz, cz + 1)
            ):
                fallback.append(pos)
                continue
            fut = self._future()
            self._parallel_inflight[key] = fut
            owned[key] = fut
            to_run.append(pos)

        if to_run:
            rev = self.revision
            try:
                shared = None
                if (spec[0] in ('landscape', 'nether') and workers.layout.chunk_workers > 1
                        and self.prepared.max_entries and self.prepared.max_bytes and len(to_run) <= 8):
                    shared = await self._neighbors(instance, spec, to_run, rev)
                built = await workers.build_lit_chunks(spec, to_run, max_cells=self.max_cells, prepared=shared)
                valid = self._active and instance.lighting is self and self.revision == rev
                for cx, cz, section_data, light_data_raw, heightmaps in built:
                    pos = (cx, cz)
                    key = (instance, cx, cz)
                    lit = LitChunk(section_data, light_data_raw, heightmaps)
                    fut = owned.pop(key, None)
                    if self._parallel_inflight.get(key) is fut:
                        self._parallel_inflight.pop(key, None)
                    if valid:
                        self.cache.put(key, lit, lit.byte_size)
                        results[pos] = lit
                        if fut is not None and not fut.done():
                            fut.set_result(lit)
                    else:
                        fallback.append(pos)
                        if fut is not None and not fut.done():
                            fut.set_result(None)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                summary = _error_summary(exc)
                for key, fut in owned.items():
                    if self._parallel_inflight.get(key) is fut:
                        self._parallel_inflight.pop(key, None)
                    if not fut.done():
                        fut.set_exception(summary)
                owned.clear()
                raise
            finally:
                for key, fut in owned.items():
                    if self._parallel_inflight.get(key) is fut:
                        self._parallel_inflight.pop(key, None)
                    if not fut.done():
                        fut.set_result(None)

        for pos, (wait_rev, fut) in await_futures.items():
            lit = await asyncio.shield(fut)
            if lit is not None and self._active and instance.lighting is self and self.revision == wait_rev:
                results[pos] = lit
            else:
                fallback.append(pos)

        fallback_packets = {}
        for cx, cz in fallback:
            fallback_packets[(cx, cz)] = await self.chunk(instance, cx, cz)

        return [
            results[(cx, cz)].packet(cx, cz) if (cx, cz) in results else fallback_packets[(cx, cz)]
            for cx, cz in coord_list
        ]

    def _ensure_worker(self):
        if self._active and self.worker_error is None and (self._worker is None or self._worker.done()):
            self._worker = asyncio.create_task(self._run(), name='lighting')
        self._wake.set()

    def _guard(self, job):
        if not self._active or job.key[0].lighting is not self:
            raise _AbandonedBuild()
        if not job.waiters and not job.publish:
            raise _AbandonedBuild()
        if job.dirty:
            raise _StaleBuild()

    async def _build(self, job):
        instance, cx, cz = job.key
        work = CooperativeWork(self.work_ms, lambda: self._guard(job))
        chunks = []
        for z in range(cz-1, cz+2):
            for x in range(cx-1, cx+2):
                key = (instance, x, z)
                prepared = self.prepared.get(key)
                if prepared is None:
                    raw = instance._read_blocks(x, z, cache=False)
                    native = copy.deepcopy(raw) if (x, z) in instance._modified else raw
                    await work.pause()
                    prepared = await prepare_chunk(native, instance.encoder, self.data, work)
                    self.prepared.put(key, prepared, prepared.byte_size)
                chunks.append(prepared)
                await work.pause()
        result = await self.engine.solve(chunks, instance.encoder, work)
        self._guard(job)
        return result

    @staticmethod
    def _may_load(player, cx, cz):
        if player.connection.closing:
            return False
        tracker = player._handler.tracker
        return tracker._inside(cx, cz, tracker.center, tracker.radius)

    def _queue_dirty(self, key, due):
        if key in self._dirty:
            old = self._dirty[key]
            self._dirty[key] = due if old is None else min(due, old)
        elif len(self._dirty) < self.max_dirty:
            self._dirty[key] = due
        else:
            instance = key[0]
            self._resync[instance] = self._view_chunks(instance)
            self._resync_required.add(instance)
            for old in tuple(self._dirty):
                if old[0] is instance:
                    self._dirty.pop(old)

    def notify(self, instance, positions):
        """Coalesce live updates after a caller has committed world changes."""
        if not self._active or instance.lighting is not self or not instance.players:
            return
        due = self.clock() + self.coalesce_delay
        changed = False
        for x, _, z in positions:
            changed = True
            for cx in range(x//16-1, x//16+2):
                for cz in range(z//16-1, z//16+2):
                    self._queue_dirty((instance, cx, cz), due)
        if changed:
            self._ensure_worker()

    def on_blocks(self, event):
        self.notify(event.instance, [position for position, before, after in event.changes
                                    if self.data.different(before, after)])

    def on_view(self, event):
        instance = event.player.instance
        if instance is None or instance.lighting is not self:
            return
        now = self.clock()
        changed = False
        for key in self._dirty:
            if key[0] is instance and self._dirty[key] is None:
                self._dirty[key] = now
                changed = True
        if instance in self._resync_required:
            self._resync[instance] = self._view_chunks(instance)
            changed = True
        if changed:
            self._ensure_worker()

    @staticmethod
    def _views_inflight(instance):
        # Radial ACK-prefix ordering means four visible square corners also
        # establish every interior chunk, including overlap with the old view.
        for player in instance.players:
            if player.connection.closing:
                continue
            if getattr(player._handler, '_partial_loaded', None) is not None:
                return True
            tracker = player._handler.tracker
            if tracker.center is None:
                continue
            cx, cz = tracker.center
            radius = tracker.radius
            if not all(player.has_chunk(x, z) for x, z in
                       ((cx-radius, cz-radius), (cx-radius, cz+radius),
                        (cx+radius, cz-radius), (cx+radius, cz+radius))):
                return True
        return False

    @staticmethod
    def _view_chunks(instance):
        # Lazy geometry scan; no permanent per-player coordinate set.
        for player in tuple(instance.players):
            tracker = player._handler.tracker
            center, radius = tracker.center, tracker.radius
            if center is not None:
                for z in range(center[1]-radius, center[1]+radius+1):
                    for x in range(center[0]-radius, center[0]+radius+1):
                        yield player, x, z

    def _pump_resync(self):
        for instance, cursor in tuple(self._resync.items()):
            for _ in range(64):
                if len(self._dirty) >= self.max_dirty:
                    return
                try:
                    player, x, z = next(cursor)
                except StopIteration:
                    self._resync.pop(instance, None)
                    if not self._views_inflight(instance):
                        self._resync_required.discard(instance)
                    break
                if player.instance is instance and not player.connection.closing and player.has_chunk(x, z):
                    self._queue_dirty((instance, x, z), self.clock())

    def _promote_dirty(self):
        now = self.clock()
        for key, due in tuple(self._dirty.items()):
            if due is None or due > now:
                continue
            instance, cx, cz = key
            peers = [player for player in instance.players if player.instance is instance
                     and not player.connection.closing and player.has_chunk(cx, cz)]
            if peers:
                job = self._pending.get(key)
                if job is not None:
                    job.publish = True
                elif len(self._pending) < max(1, self.max_pending // 2):
                    self._pending[key] = _Job(key, publish=True)
                else:
                    break
                self._dirty[key] = None
            elif any(self._may_load(player, cx, cz) for player in instance.players):
                self._dirty[key] = None
            else:
                self._dirty.pop(key)

    async def _publish(self, job, result):
        instance, cx, cz = job.key
        packet = LightUpdate(cx, cz, result.light_data)
        peers = tuple(player for player in instance.players if player.instance is instance
                      and not player.connection.closing and player.has_chunk(cx, cz))

        async def send(player):
            if job.dirty or not self._active or player.instance is not instance or not player.has_chunk(cx, cz):
                return
            token = _WRITER.set(self)
            try:
                await asyncio.wait_for(player.connection.send(packet), .25)
            except (ConnectionError, OSError, asyncio.TimeoutError):
                await player.connection.close()
            finally:
                _WRITER.reset(token)

        for first in range(0, len(peers), 16):
            await asyncio.gather(*(send(player) for player in peers[first:first+16]))
        if job.dirty and self._active:
            self._queue_dirty(job.key, self.clock())
        elif not any(self._may_load(player, cx, cz) and not player.has_chunk(cx, cz)
                     for player in instance.players):
            self._dirty.pop(job.key, None)

    async def _run(self):
        try:
            while self._active:
                self._pump_resync()
                self._promote_dirty()
                if not self._pending:
                    deadlines = [due for due in self._dirty.values() if due is not None]
                    if not deadlines:
                        if self._resync:
                            await asyncio.sleep(0)
                            continue
                        return
                    delay = max(0, min(deadlines) - self.clock())
                    self._wake.clear()
                    timer = asyncio.get_running_loop().call_later(delay, self._wake.set)
                    try:
                        await self._wake.wait()
                    finally:
                        timer.cancel()
                    continue
                key, job = next(iter(self._pending.items()))
                self._current = job
                job.dirty = False
                try:
                    result = self.cached(*key)
                    if result is None:
                        result = await self._build(job)
                        self.cache.put(key, result, result.byte_size)
                    self._pending.pop(key, None)
                    if job.future is not None and not job.future.done():
                        job.future.set_result(result)
                    if job.publish:
                        await self._publish(job, result)
                except _StaleBuild:
                    if self._pending.get(key) is job:
                        self._pending.move_to_end(key)
                    await asyncio.sleep(0)
                except _AbandonedBuild:
                    self._pending.pop(key, None)
                    self._fail(job, RuntimeError('lighting request abandoned'))
                finally:
                    self._current = None
        except asyncio.CancelledError:
            if self._active:
                error = RuntimeError('lighting worker was cancelled; call resume()')
                self.worker_error = _error_summary(error)
                for job in self._pending.values():
                    self._fail(job, error)
                self._pending.clear()
                for key in self._dirty:
                    if self._dirty[key] is None:
                        self._dirty[key] = self.clock()
            raise
        except Exception as error:
            self.worker_error = _error_summary(error)
            log.exception('Lighting worker stopped')
            for job in self._pending.values():
                self._fail(job, error)
            self._pending.clear()
        finally:
            self._current = self._worker = None
            for collection in (self._pending, self._dirty, self._resync, self._resync_required):
                if not collection:
                    collection.clear()

    def resume(self):
        if not self._active:
            raise RuntimeError('lighting service is not installed')
        self.worker_error = None
        for key in self._dirty:
            if self._dirty[key] is None:
                self._dirty[key] = self.clock()
        if self._pending or self._dirty or self._resync:
            self._ensure_worker()

    async def close(self):
        self._active = False
        for job in self._pending.values():
            self._fail(job, RuntimeError('lighting service closed'))
        self._pending.clear()
        for fut in self._parallel_inflight.values():
            if not fut.done():
                fut.set_exception(RuntimeError('lighting service closed'))
        self._parallel_inflight.clear()
        task = self._worker
        if task is not None and task is not asyncio.current_task() and _WRITER.get() is not self:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._dirty.clear()
        self._resync.clear()
        self._resync_required.clear()
        self.cache.clear()
        self.prepared.clear()
        for instance in tuple(self._instances):
            self.detach(instance)
        self._wake.set()
