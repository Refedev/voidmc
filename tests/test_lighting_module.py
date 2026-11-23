import asyncio
import gc
from types import SimpleNamespace
import unittest
import weakref
from unittest.mock import patch

from mcserver import PlatformGenerator, Server
from mcserver.modules.lighting import LightingModule
from mcserver.modules.block_interaction import broadcast_changes
from mcserver.protocol.packets.light import LightUpdate
from mcserver.world.chunk_tracker import ChunkTracker
from light_helpers import level, light_layers
from test_lighting_data import state


class Peer:
    def __init__(self, world, *, ack=True):
        self.instance, self.ack = world, ack
        self.sent, self.callback = [], None
        tracker = ChunkTracker()
        tracker.update(0, 0, 0)
        self._handler = SimpleNamespace(tracker=tracker)
        self.connection = SimpleNamespace(closing=False, play_joined=True, send=self.send, close=self.close)
        world.players.add(self)

    def has_chunk(self, x, z):
        tracker = self._handler.tracker
        return self.ack and tracker._inside(x, z, tracker.center, tracker.radius)

    async def send(self, packet):
        self.sent.append(packet)
        if self.callback is not None:
            await self.callback(packet)

    async def close(self):
        self.connection.closing = True


async def idle(module):
    while module._worker is not None:
        await asyncio.wait_for(asyncio.shield(module._worker), 3)


class LightingModuleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('world')
        self.module = LightingModule(self.world, coalesce_delay=.001)
        self.handle = self.server.install(self.module)

    async def asyncTearDown(self):
        await self.handle.aclose()
        self.world.players.clear()
        self.assertIsNone(self.world.lighting)
        self.assertFalse(self.module._instances)
        self.assertFalse(self.module.cache)
        self.assertFalse(self.module.prepared)
        self.assertFalse(self.module._pending)
        self.assertFalse(self.module._dirty)
        self.assertFalse(self.module._resync)
        self.assertFalse(self.module._resync_required)
        self.assertIsNone(self.module._worker)

    async def test_installed_idle_service_has_no_worker_or_requests(self):
        before = len(asyncio.all_tasks())
        await asyncio.sleep(.01)
        self.assertEqual(len(asyncio.all_tasks()), before)
        self.assertIsNone(self.module._worker)
        self.assertEqual((self.module.pending_count, self.module.dirty_count, self.module._waiters), (0, 0, 0))

    async def test_requests_coalesce_and_sync_misses_require_explicit_async_api(self):
        with self.assertRaises(RuntimeError):
            self.world.chunk(0, 0)
        original = self.module.engine.solve
        with patch.object(self.module.engine, 'solve', side_effect=original) as solve:
            packets = await asyncio.gather(*(self.world.chunk_async(0, 0) for _ in range(10)))
        self.assertEqual(solve.call_count, 1)
        self.assertTrue(all(packet.light_data is packets[0].light_data for packet in packets))
        self.assertEqual(self.world.chunk(0, 0).light_data, packets[0].light_data)
        await idle(self.module)

    async def test_one_cancelled_waiter_does_not_cancel_shared_result(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.module._build

        async def hold(job):
            entered.set()
            await release.wait()
            return await original(job)

        with patch.object(self.module, '_build', side_effect=hold):
            first = asyncio.create_task(self.world.chunk_async(0, 0))
            second = asyncio.create_task(self.world.chunk_async(0, 0))
            await entered.wait()
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            release.set()
            packet = await second
        self.assertEqual(len(packet.light_data), 53322)
        self.assertEqual(self.module._waiters, 0)

    async def test_request_and_waiter_limits_refuse_without_growing_queues(self):
        self.module.max_pending, self.module.max_waiters = 1, 2
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.module._build

        async def hold(job):
            entered.set()
            await release.wait()
            return await original(job)

        with patch.object(self.module, '_build', side_effect=hold):
            first = asyncio.create_task(self.world.chunk_async(0, 0))
            await entered.wait()
            with self.assertRaises(MemoryError):
                await self.world.chunk_async(1, 0)
            second = asyncio.create_task(self.world.chunk_async(0, 0))
            await asyncio.sleep(0)
            with self.assertRaises(MemoryError):
                await self.world.chunk_async(0, 0)
            self.assertEqual((self.module.pending_count, self.module._waiters), (1, 2))
            release.set()
            await asyncio.gather(first, second)

    async def test_edit_while_solving_discards_old_build_before_reply_and_cache(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.module.engine.solve
        calls = 0

        async def hold(chunks, encoder, work):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                await release.wait()
            return await original(chunks, encoder, work)

        with patch.object(self.module.engine, 'solve', side_effect=hold):
            request = asyncio.create_task(self.world.chunk_async(0, 0))
            await entered.wait()
            self.world.set_block(0, 64, 0, state('torch'))
            release.set()
            packet = await request
        self.assertGreaterEqual(calls, 2)
        self.assertEqual(level(light_layers(packet.light_data)[1], 0, 64, 0), 14)
        self.assertEqual(self.world.chunk(0, 0).light_data, packet.light_data)

    async def test_external_worker_cancel_fails_waiter_and_can_resume(self):
        entered = asyncio.Event()

        async def hold(job):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(self.module, '_build', side_effect=hold):
            request = asyncio.create_task(self.world.chunk_async(0, 0))
            await entered.wait()
            worker = self.module._worker
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            with self.assertRaises(RuntimeError):
                await request
        self.assertIsNotNone(self.module.worker_error)
        self.module.resume()
        await self.world.chunk_async(0, 0)

    async def test_relight_waits_for_chunk_ack_and_then_goes_idle(self):
        peer = Peer(self.world, ack=False)
        self.world.set_block(0, 64, 0, state('torch'))
        self.module.notify(self.world, ((0, 64, 0),))
        await idle(self.module)
        self.assertFalse(peer.sent)
        self.assertEqual(self.module.dirty_count, 1)
        peer.ack = True
        self.module.on_view(SimpleNamespace(player=peer))
        await idle(self.module)
        self.assertEqual(len(peer.sent), 1)
        self.assertIsInstance(peer.sent[0], LightUpdate)
        self.assertEqual(level(light_layers(peer.sent[0].light_data)[1], 0, 64, 0), 14)
        self.assertFalse(self.module._dirty)

    async def test_dirty_overflow_preserves_deferred_ack_resync_without_idle_worker(self):
        self.module.max_dirty = 1
        peer = Peer(self.world, ack=False)
        self.world.set_block(0, 64, 0, state('torch'))
        self.module.notify(self.world, ((0, 64, 0),))
        self.assertLessEqual(self.module.dirty_count, 1)
        await idle(self.module)
        self.assertFalse(peer.sent)
        self.assertIn(self.world, self.module._resync_required)
        peer.ack = True
        self.module.on_view(SimpleNamespace(player=peer))
        await idle(self.module)
        self.assertTrue(peer.sent)
        self.assertEqual(level(light_layers(peer.sent[-1].light_data)[1], 0, 64, 0), 14)
        self.assertFalse(self.module._resync_required)

    async def test_mutation_during_publish_is_repaired_from_latest_source(self):
        peer = Peer(self.world)
        changed = False

        async def mutate(packet):
            nonlocal changed
            if not changed:
                changed = True
                self.world.set_block(0, 64, 0, 0)
                self.module.notify(self.world, ((0, 64, 0),))

        peer.callback = mutate
        self.world.set_block(0, 64, 0, state('torch'))
        self.module.notify(self.world, ((0, 64, 0),))
        await idle(self.module)
        self.assertGreaterEqual(len(peer.sent), 2)
        self.assertTrue(all(value is None for value in light_layers(peer.sent[-1].light_data)[1]))
        self.assertFalse(self.module._dirty)

    async def test_reentrant_uninstall_from_writer_finishes_without_waiting_on_itself(self):
        peer = Peer(self.world)

        async def uninstall(packet):
            await self.handle.aclose()

        peer.callback = uninstall
        self.world.set_block(0, 64, 0, state('torch'))
        self.module.notify(self.world, ((0, 64, 0),))
        await idle(self.module)
        self.assertIsNone(self.world.lighting)
        self.assertFalse(self.module._active)

    async def test_volume_limit_is_visible_and_retry_after_budget_change_is_safe(self):
        self.module.engine.max_cells = 4096
        self.world.set_block(0, 64, 0, state('torch'))
        with self.assertLogs(level='ERROR'):
            with self.assertRaises(MemoryError):
                await self.world.chunk_async(0, 0)
        self.assertIsInstance(self.module.worker_error, MemoryError)
        self.assertFalse(self.module._pending)
        self.module.engine.max_cells = 2_000_000
        self.module.resume()
        packet = await self.world.chunk_async(0, 0)
        self.assertEqual(level(light_layers(packet.light_data)[1], 0, 64, 0), 14)

    async def test_disabled_caches_and_removed_instances_release_light_ownership(self):
        self.module.cache.max_bytes = self.module.prepared.max_bytes = 0
        await self.world.chunk_async(0, 0)
        self.assertFalse(self.module.cache)
        self.assertFalse(self.module.prepared)
        other = self.server.create_instance('other')
        self.module.attach(other)
        await other.chunk_async(0, 0)
        self.server.remove_instance(other)
        self.assertIsNone(other.lighting)
        self.assertNotIn(other, self.module._instances)

    async def test_expensive_shadow_calculation_allows_another_coroutine_to_progress(self):
        self.world.generator = PlatformGenerator(radius=32, y=100)
        self.module.work_ms = .1
        running, ticks = True, 0

        async def ticker():
            nonlocal ticks
            while running:
                ticks += 1
                await asyncio.sleep(0)

        task = asyncio.create_task(ticker())
        try:
            await self.world.chunk_async(0, 0)
        finally:
            running = False
            await task
        self.assertGreater(ticks, 10)

    async def test_barrel_open_change_publishes_block_without_unnecessary_relight(self):
        peer = Peer(self.world)
        closed = state('barrel', facing='north', open=False)
        opened = state('barrel', facing='north', open=True)
        self.world.set_block(0, 64, 0, closed)
        await self.world.chunk_async(0, 0)
        self.world.set_block(0, 64, 0, opened)
        await broadcast_changes(self.world, {(0, 64, 0): opened}, previous={(0, 64, 0): closed})
        self.assertTrue(peer.sent)
        self.assertFalse(any(isinstance(packet, LightUpdate) for packet in peer.sent))
        self.assertIsNone(self.module._worker)
        self.assertFalse(self.module._dirty)

    async def test_worker_error_does_not_pin_failed_build_scratch_buffers(self):
        class Scratch:
            pass

        references = []

        async def fail(job):
            scratch = Scratch()
            scratch.buffer = bytearray(1024 * 1024)
            references.append(weakref.ref(scratch))
            raise ValueError('synthetic build failure')

        failed = False
        with patch.object(self.module, '_build', side_effect=fail), patch('mcserver.modules.lighting.log.exception'):
            try:
                await self.world.chunk_async(0, 0)
            except ValueError:
                # assertRaises clears the exception traceback and would mask
                # retention by the service's public worker_error reference.
                failed = True
        await asyncio.sleep(0)
        gc.collect()
        self.assertTrue(failed)
        self.assertEqual(str(self.module.worker_error), 'synthetic build failure')
        self.assertIsNone(references[0]())
