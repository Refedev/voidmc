"""26.1 live view/simulation limits, deltas and batch ownership."""
import asyncio
from itertools import islice
from random import Random
import unittest
from unittest.mock import patch

from mcserver import PlayerSettingsEvent, Server, ServerConfig, ServerDistancesChangedEvent
from mcserver.events import ChunkPreparedEvent
from mcserver.protocol.buffer import PacketWriter
from mcserver.protocol.packets.play import (
    ChunkBatchFinished, JoinGame, PlayClientInformation, SetCenterChunk,
    UnloadChunk, ChunkDataAndLight,
)
from mcserver.world.chunk_tracker import AckMask, ChunkTracker
from test_framework import Client


def square(cx, cz, r):
    return {(x, z) for x in range(cx-r, cx+r+1) for z in range(cz-r, cz+r+1)}


class PlanTests(unittest.TestCase):
    def test_partial_flight_prioritizes_center_then_direction_without_changing_coverage(self):
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (-1, 1)):
            tracker = ChunkTracker()
            tracker.update(-4, 2, 3)
            mask = AckMask((-4, 2), 3)
            mask.add(-4, 2)
            cx, cz = -4 + dx, 2 + dz
            loads, unloads = tracker.plan(cx, cz, 3, mask, anticipate=True)
            ordered = list(loads)
            self.assertEqual(ordered[:2], [(cx, cz), (cx + dx, cz + dz)])
            self.assertCountEqual(ordered, square(cx, cz, 3) - {(-4, 2)})
            self.assertEqual(list(unloads), [])
            # Without a mask, the radial watermark must still describe every prefix.
            loads, _ = tracker.plan(cx + 1, cz, 3, anticipate=True)
            expected = square(cx + 1, cz, 3) - square(cx, cz, 3)
            self.assertEqual(list(loads), sorted(expected, key=lambda p: tracker.order_key(*p, (cx + 1, cz), 3)))

    def test_partial_transition_deltas_and_ack_order(self):
        rng = Random(104)
        tracker = ChunkTracker()
        old, confirmed = None, set()
        for _ in range(100):
            x, z, radius = rng.randrange(-10, 10), rng.randrange(-10, 10), rng.randrange(2, 11)
            loads, unloads = tracker.plan(x, z, radius, old)
            wanted = square(x, z, radius)
            self.assertEqual(set(unloads), confirmed - wanted)
            ordered = sorted(wanted - confirmed, key=lambda p: tracker.order_key(*p, (x, z), radius))
            self.assertEqual(list(loads), ordered)
            confirmed = (confirmed & wanted) | set(ordered[:rng.randrange(len(ordered) + 1)])
            old = AckMask((x, z), radius)
            for pos in confirmed:
                old.add(*pos)
            self.assertEqual({p for p in wanted if old.contains(*p)}, confirmed)

    def test_first_batch_is_lazy_at_maximum_radius(self):
        mask = AckMask((-32, 32), 32)
        self.assertEqual(len(mask.bits), 529)
        mask.add(-64, 0)
        mask.add(0, 64)
        self.assertTrue(mask.contains(0, 64))
        self.assertFalse(mask.contains(-65, 0))
        tracker = ChunkTracker()
        loads, unloads = tracker.plan(-32, 32, 32)
        self.assertIs(iter(loads), loads)
        self.assertEqual(list(islice(loads, 3)), [(-32, 32), (-33, 32), (-32, 31)])
        self.assertEqual(list(unloads), [])
        self.assertEqual(sum(1 for _ in loads), 4222)


class DistanceTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=4,
                                          simulation_distance=3, chunk_batch_size=4, worker_cores=1))
        self.world = self.server.create_instance('world')
        self.server.default_instance = self.world
        self.addAsyncCleanup(self.server.shutdown)
        sock = (await self.server.start()).sockets[0]
        self.client = await Client.open(sock.getsockname()[1])
        self.addAsyncCleanup(self.client.close)
        self.settings = asyncio.Event()
        self.server.events.on(PlayerSettingsEvent, lambda e: self.settings.set())

    async def set_request(self, n):
        self.settings.clear()
        data = (PacketWriter().write_string('en_us').write_byte(n).write_varint(0).write_bool(True)
                .write_ubyte(127).write_varint(1).write_bool(False).write_bool(True).write_varint(0).getvalue())
        await self.client.send(PlayClientInformation.ID, data)
        await asyncio.wait_for(self.settings.wait(), 3)

    async def recv(self):
        return await asyncio.wait_for(self.client.recv(), 3)

    async def join(self):
        await self.client.configure('Ranger')
        pid, reader = await self.recv()
        self.assertEqual(pid, JoinGame.ID)
        reader.read_int()
        reader.read_bool()
        for _ in range(reader.read_varint()):
            reader.read_string()
        reader.read_varint()
        self.assertEqual((reader.read_varint(), reader.read_varint()), (4, 3))
        self.player = next(iter(self.world.players))

    async def finish(self):
        task = self.player._handler._chunk_task
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), 3)

    async def test_server_limits_are_distinct_from_the_client_request(self):
        await self.join()
        chunks, _, _ = await self.client.load()
        await self.finish()
        self.assertEqual(len(chunks), 25)
        self.assertFalse(self.player.has_chunk(3, 0))
        changed = []
        self.server.events.on(ServerDistancesChangedEvent, changed.append)
        await self.server.set_view_distance(5)
        await self.server.set_simulation_distance(1)
        for packet_id, value in ((0x5f, 5), (0x6f, 1)):
            pid, reader = await self.recv()
            self.assertEqual((pid, reader.read_varint(), reader.remaining()), (packet_id, value, 0))
        self.assertEqual([e.active_radius for e in changed], [3, 1])
        self.assertIsNone(self.player._handler._chunk_task)
        await self.set_request(10)
        extra, _, _ = await self.client.load(96)
        await self.finish()
        self.assertEqual({(c['x'], c['z']) for c in extra}, square(0, 0, 5) - square(0, 0, 2))
        self.assertTrue(self.player.has_chunk(5, 5))
        await self.server.set_view_distance(2)
        await self.finish()
        self.assertFalse(self.player.has_chunk(3, 0))
        self.assertTrue(self.player.has_chunk(2, 2))
        pid, r = await self.recv()
        self.assertEqual((pid, r.read_varint()), (0x5f, 2))
        self.assertEqual((await self.recv())[0], SetCenterChunk.ID)
        gone = set()
        for _ in range(96):
            pid, r = await self.recv()
            self.assertEqual(pid, UnloadChunk.ID)
            z, x = r.read_int(), r.read_int()
            gone.add((x, z))
        self.assertEqual(gone, square(0, 0, 5) - square(0, 0, 2))

    async def test_shrink_during_a_batch_only_unloads_confirmed_data(self):
        await self.join()
        await self.client.load()
        await self.finish()
        await self.set_request(4)
        inflight = []
        while True:
            pid, r = await self.recv()
            if pid == ChunkDataAndLight.ID:
                inflight.append((r.read_int(), r.read_int()))
            elif pid == ChunkBatchFinished.ID:
                self.assertEqual(r.read_varint(), 4)
                break
        self.assertEqual(len(inflight), 4)
        self.assertFalse(any(self.player.has_chunk(*pos) for pos in inflight))
        await self.server.set_view_distance(2)
        self.assertEqual((await self.recv())[0], 0x5f)
        self.assertTrue(self.player._handler._awaiting_batch)
        await self.client.ack()
        await self.finish()
        self.assertEqual((await self.recv())[0], SetCenterChunk.ID)
        gone = []
        for _ in inflight:
            pid, r = await self.recv()
            self.assertEqual(pid, UnloadChunk.ID)
            z, x = r.read_int(), r.read_int()
            gone.append((x, z))
        self.assertCountEqual(gone, inflight)
        self.assertIsNone(self.player._handler._partial_loaded)
        self.assertTrue(all(self.player.has_chunk(*pos) for pos in square(0, 0, 2)))

    async def test_ack_during_preparation_does_not_confirm_unpublished_chunks(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def preparing(event):
            if not entered.is_set():
                entered.set()
                await release.wait()

        self.server.events.on(ChunkPreparedEvent, preparing)
        await self.join()
        await asyncio.wait_for(entered.wait(), 3)
        await self.client.ack()
        await self.set_request(2)  # Same reader, after the premature ACK.
        release.set()
        while (await self.recv())[0] != ChunkBatchFinished.ID:
            pass
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.client.recv(), .05)
        self.assertFalse(self.player.has_chunk(0, 0))
        await self.client.ack()
        await self.client.load(21)
        await self.finish()
        self.assertTrue(self.player.has_chunk(0, 0))

    async def test_ack_before_transport_write_is_ignored(self):
        entered = asyncio.Event()
        lock = None

        async def hold_writer(event):
            nonlocal lock
            if not entered.is_set():
                lock = event.player.connection._send_lock
                await lock.acquire()
                entered.set()

        self.server.events.on(ChunkPreparedEvent, hold_writer)
        await self.join()
        await asyncio.wait_for(entered.wait(), 3)
        try:
            await self.client.ack()
            await self.set_request(2)
            self.assertFalse(self.player._handler._batch_ack.is_set())
            self.assertFalse(self.player._handler._awaiting_batch)
        finally:
            lock.release()
        await self.client.load()
        await self.finish()
        self.assertTrue(self.player.has_chunk(2, 2))

    async def test_moving_during_generation_sends_overlap_and_repairs_holes_after_turn(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = type(self.world).chunks_async

        async def hold(world, coords):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(world, coords)

        with patch.object(type(self.world), 'chunks_async', hold):
            await self.join()
            await asyncio.wait_for(entered.wait(), 3)
            await self.player.teleport(32.5, 64., .5)
            release.set()
            first = []
            while True:
                pid, reader = await self.recv()
                if pid == ChunkDataAndLight.ID:
                    first.append((reader.read_int(), reader.read_int()))
                elif pid == ChunkBatchFinished.ID:
                    self.assertEqual(reader.read_varint(), len(first))
                    break
            self.assertCountEqual(first, [(0, 0), (0, -1), (0, 1)])
            self.assertFalse(any(self.player.has_chunk(*pos) for pos in first))
            # Revert while the filtered batch is still unacknowledged.
            await self.player.teleport(.5, 64., .5)
            await self.client.ack()
            rest, _, _ = await self.client.load(25 - len(first))
            await self.finish()
        received = first + [(c['x'], c['z']) for c in rest]
        self.assertCountEqual(received, square(0, 0, 2))
        self.assertTrue(all(self.player.has_chunk(*pos) for pos in received))
        self.assertIsNone(self.player._handler._partial_loaded)

    async def test_change_before_first_batch_discards_stale_work(self):
        self.server.cfg.chunk_prefetch_batches = 0
        entered, release = asyncio.Event(), asyncio.Event()
        original = type(self.world).chunks_async

        async def hold(world, coords):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(world, coords)

        with patch.object(type(self.world), 'chunks_async', hold):
            await self.join()
            await asyncio.wait_for(entered.wait(), 3)
            await self.player.teleport(-160.5, 64.0, 160.5)
            release.set()
            chunks, _, _ = await self.client.load()
            await self.finish()
        self.assertEqual({(c['x'], c['z']) for c in chunks}, square(-11, 10, 2))
        self.assertFalse(self.player.has_chunk(0, 0))
        self.assertIsNone(self.player._handler._partial_loaded)

    async def start_move(self):
        await self.player.teleport(32.5, 64., .5)
        batch = []
        while True:
            pid, reader = await self.recv()
            if pid == ChunkDataAndLight.ID:
                batch.append((reader.read_int(), reader.read_int()))
            elif pid == ChunkBatchFinished.ID:
                self.assertEqual(reader.read_varint(), 4)
                self.assertEqual(len(batch), 4)
                return batch

    async def test_moving_prefetch_is_bounded_and_refreshes_edits_before_sending(self):
        await self.join()
        await self.client.load()
        await self.finish()
        self.server.cfg.chunk_prefetch_batches = 8
        completed = []
        ready = asyncio.Event()
        original = type(self.world).chunks_async

        async def record(world, coords):
            result = await original(world, coords)
            completed.append(tuple(coords))
            if len(completed) == 2:
                ready.set()
            return result

        with patch.object(type(self.world), 'chunks_async', record):
            first = await self.start_move()
            await asyncio.wait_for(ready.wait(), 3)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(self.client.recv(), .05)
            self.assertEqual(list(map(len, completed)), [4, 4])
            self.assertFalse(any(self.player.has_chunk(*pos) for batch in completed for pos in batch))
            cx, cz = completed[1][0]
            self.assertTrue(self.world.set_block(cx * 16, 64, cz * 16, 1))
            await self.client.ack()
            rest, _, _ = await self.client.load(6)
            await self.finish()
        self.assertEqual(completed[1], completed[2])
        by_pos = {(c['x'], c['z']): c['nonair'] for c in rest}
        self.assertEqual(by_pos[cx, cz], 1)
        self.assertCountEqual(first + list(by_pos), square(2, 0, 2) - square(0, 0, 2))

    async def test_distant_turn_cancels_moving_prefetch_and_releases_old_view(self):
        await self.join()
        await self.client.load()
        await self.finish()
        original = type(self.world).chunks_async
        entered, cancelled = asyncio.Event(), asyncio.Event()
        calls = 0

        async def hold_second(world, coords):
            nonlocal calls
            calls += 1
            if calls == 2:
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return await original(world, coords)

        with patch.object(type(self.world), 'chunks_async', hold_second):
            await self.start_move()
            await asyncio.wait_for(entered.wait(), 3)
            await self.player.teleport(-160.5, 64., 160.5)
            await self.client.ack()
            await asyncio.wait_for(cancelled.wait(), 3)
            rest, _, _ = await self.client.load()
            await self.finish()
        self.assertCountEqual([(c['x'], c['z']) for c in rest], square(-11, 10, 2))
        self.assertFalse(self.player.has_chunk(3, 0))
        self.assertIsNone(self.player._handler._partial_loaded)

    async def test_adjacent_turn_reuses_unacknowledged_prefetch_without_duplicate_chunks(self):
        await self.join()
        await self.client.load()
        await self.finish()
        original = type(self.world).chunks_async
        built = []
        ready = asyncio.Event()

        async def record(world, coords):
            built.extend(coords)
            if len(built) == 8:
                ready.set()
            return await original(world, coords)

        with patch.object(type(self.world), 'chunks_async', record):
            first = await self.start_move()
            await asyncio.wait_for(ready.wait(), 3)
            await self.player.teleport(48.5, 64., .5)
            await self.client.ack()
            rest, _, _ = await self.client.load(11)
            await self.finish()
        expected = square(3, 0, 2) - square(0, 0, 2)
        self.assertCountEqual(first + [(c['x'], c['z']) for c in rest], expected)
        self.assertCountEqual(built, expected)
        self.assertTrue(all(self.player.has_chunk(*pos) for pos in square(3, 0, 2)))
        self.assertIsNone(self.player._handler._partial_loaded)

    async def test_moving_with_prefetch_disabled_waits_for_ack_before_building(self):
        self.server.cfg.chunk_prefetch_batches = 0
        await self.join()
        await self.client.load()
        await self.finish()
        original = type(self.world).chunks_async
        calls = []

        async def record(world, coords):
            calls.append(tuple(coords))
            return await original(world, coords)

        with patch.object(type(self.world), 'chunks_async', record):
            first = await self.start_move()
            await self.set_request(2)
            self.assertEqual(calls, [tuple(first)])
            await self.client.ack()
            await self.client.load(6)
            await self.finish()
