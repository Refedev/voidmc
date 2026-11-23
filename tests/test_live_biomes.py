"""Native biome wire layout and live ACK-view repair over real TCP."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import ChunkBlocks, CommandEvent, PlayerLoginEvent, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.modules.lighting import LightingModule
from mcserver.protocol.buffer import PacketReader, encode_varint
from mcserver.protocol.packets.play import ChunkBiomes, MAX_CHUNK_BIOME_BYTES, MAX_CHUNK_BIOME_ROWS
from test_visibility import RecordingClient
from test_worldgen_tcp import section_biomes


NATIVE = json.loads((Path(__file__).parent/'data/chunk_biomes_native.json').read_bytes())


def biome_packets(body, sections):
    """Independent wire reader using two consecutive signed 32-bit words."""
    reader = PacketReader(body)
    chunks = {}
    for _ in range(reader.read_varint()):
        z, x = reader.read_int(), reader.read_int()
        palettes = PacketReader(reader.read_byte_array())
        rows = []
        for _ in range(sections):
            bits = palettes.read_ubyte()
            if bits == 0:
                rows.append((bits, [palettes.read_varint()] * 64))
                continue
            palette = [palettes.read_varint() for _ in range(palettes.read_varint())] if bits <= 3 else None
            row = []
            per_word = 64 // bits
            for start in range(0, 64, per_word):
                word = palettes.read_long()
                for offset in range(min(per_word, 64-start)):
                    value = (word >> (offset*bits)) & ((1 << bits)-1)
                    row.append(value if palette is None else palette[value])
            rows.append((bits, row))
        if palettes.remaining():
            raise AssertionError('unexpected palette tail')
        chunks[(x, z)] = rows
    if reader.remaining():
        raise AssertionError('unexpected packet tail')
    return chunks


class NativeBiomeCodecTests(unittest.TestCase):
    def test_play_id_signed_positions_and_native_palette_widths(self):
        encoded = bytes.fromhex(NATIVE['palettes'])
        packet = ChunkBiomes(((-3, 8, encoded), (9, -16, b'\0\0')))
        self.assertEqual(Connection._encode_packet(packet), bytes.fromhex(NATIVE['wire']))
        self.assertEqual(ChunkBiomes.ID, 0x0d)
        server = Server()
        encoder = server.create_instance('test').encoder
        self.assertEqual(encoder.biome_id, NATIVE['plains'])
        for name in ('savanna', 'taiga'):
            self.assertEqual(encoder.biome_ids['minecraft:'+name], NATIVE[name])
        mixed = [encoder.biome_id] * 64
        mixed[0], mixed[-1] = NATIVE['savanna'], NATIVE['taiga']
        direct = [encoder.biome_id] * 64
        direct[:9] = NATIVE['direct']
        blocks = ChunkBlocks(encoder.min_y, encoder.height)
        blocks.set_biomes(mixed, 1)
        blocks.set_biomes(direct, 2)
        payload = encoder.encode_biomes(blocks)
        self.assertEqual(payload, encoded + bytes((0, encoder.biome_id)) * (encoder.section_count-3))
        decoded = biome_packets(Connection._encode_packet(ChunkBiomes(((-3, 8, payload),)))[1:], 24)[(-3, 8)]
        self.assertEqual(decoded[:3], [(0, [encoder.biome_id]*64), (2, mixed), (7, direct)])

    def test_framework_packet_bounds(self):
        cases = [
            ((0, 0, b''),) * (MAX_CHUNK_BIOME_ROWS+1),
            ((1 << 31, 0, b''),),
            ((0, True, b''),),
            ((0, 0, bytearray()),),
            ((0, 0, b'\0' * MAX_CHUNK_BIOME_BYTES),),
        ]
        for chunks in cases:
            with self.assertRaises(ValueError):
                Connection._encode_packet(ChunkBiomes(chunks))


async def wait_until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(.01)


class BiomePublicationTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=3))
        self.world = self.server.create_instance('main')
        self.other = self.server.create_instance('other')
        self.server.default_instance = self.world
        self.clients = []
        self.hot = self.world.encoder.biome_ids['minecraft:savanna']
        self.cold = self.world.encoder.biome_ids['minecraft:taiga']

        def on_login(event):
            if event.player.username == 'Other':
                event.instance = self.other
            elif event.player.username == 'Distant':
                event.spawn = (300.5, 64., 300.5)

        async def barrier(event):
            if event.command == 'barrier':
                await event.player.send_message('barrier')

        self.server.events.on(PlayerLoginEvent, on_login)
        self.server.events.on(CommandEvent, barrier)
        self.listener = await self.server.start()
        self.port = self.listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections or self.server._tasks or self.listener.is_serving())

    async def client(self, name='Builder', *, complete=True):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        if complete:
            await client.load()
            await client.barrier()
            await wait_until(lambda: self.player(name)._handler._chunk_task is None)
        return client

    def player(self, name='Builder'):
        return next(p for world in self.server.instances.values() for p in world.players if p.username == name)

    def updates(self, client, start=0):
        return [biome_packets(body, self.world.encoder.section_count)
                for name, body in client.packets[start:] if name == 'chunk_biomes']

    def map_sections(self, client, key):
        for name, body in client.packets:
            if name == 'map_chunk':
                reader = PacketReader(body)
                if (reader.read_int(), reader.read_int()) == key:
                    return section_biomes(body)[1]
        self.fail(f'missing map_chunk at {key}')

    async def first_batch(self, client):
        body = await client.until('position')
        await client.send(0, encode_varint(PacketReader(body).read_varint()))
        finished = PacketReader(await client.until('chunk_batch_finished'))
        self.assertEqual(finished.read_varint(), 3)
        self.assertFalse(self.player().has_chunk(0, 0))

    async def test_current_viewers_get_batched_updates_and_late_viewer_gets_same_biomes(self):
        self.world.set_block(-1, -63, -1, 86, fluid=True)
        client = await self.client()
        distant = await self.client('Distant')
        isolated = await self.client('Other')
        checkpoint = len(client.packets)
        self.world.set_biome(-1, -64, -1, self.cold)
        self.world.set_biome(0, 64, 0, self.hot)
        self.assertNotIn('_pending_biomes', self.player()._handler.__dict__)
        await self.world.publish_biomes(((-1, -1), (0, 0), (-1, -1), (18, 18)))
        for viewer in (client, distant, isolated):
            await viewer.barrier()
        update, = self.updates(client, checkpoint)
        self.assertEqual(list(update), [(-1, -1), (0, 0)])
        self.assertEqual(update[(-1, -1)][0][1][15], self.cold)
        self.assertEqual(update[(0, 0)][8][1][0], self.hot)
        self.assertFalse(self.updates(distant) or self.updates(isolated))
        self.assertFalse({'map_chunk', 'update_light'} & {name for name, _ in client.packets[checkpoint:]})
        self.assertFalse(await self.world.set_biome_live(3, 67, 3, self.hot))
        late = await self.client('Late')
        for key, biomes in update.items():
            self.assertEqual([(bits, cells) for _, _, bits, cells in self.map_sections(late, key)], biomes)
        self.assertEqual(self.map_sections(late, (-1, -1))[0][:2], (1, 1))

    async def test_biome_edit_after_map_frame_waits_for_ack_and_coalesces(self):
        client = await self.client(complete=False)
        await self.first_batch(client)
        viewer = self.player()
        self.assertEqual(self.map_sections(client, (0, 0))[8][3][0], self.world.encoder.biome_id)
        self.assertTrue(await self.world.set_biome_live(0, 64, 0, self.hot))
        self.assertTrue(await self.world.set_biome_live(0, 64, 0, self.cold))
        self.assertTrue(await self.world.set_biome_live(32, 64, 32, self.hot))
        await client.barrier()
        self.assertFalse(self.updates(client))
        self.assertEqual(tuple(viewer._handler._pending_biomes), ((0, 0),))
        await client.ack()
        await client.load(count=22)
        await client.barrier()
        await wait_until(lambda: viewer._handler._chunk_task is None)
        update, = self.updates(client)
        self.assertEqual(list(update), [(0, 0)])
        self.assertEqual(update[(0, 0)][8][1][0], self.cold)
        self.assertEqual(self.map_sections(client, (2, 2))[8][3][0], self.hot)
        self.assertNotIn('_pending_biomes', viewer._handler.__dict__)
        self.assertNotIn('_biome_batch', viewer._handler.__dict__)

    async def test_lighting_pipeline_keeps_block_fluids_and_live_biomes_consistent(self):
        self.server.install(LightingModule(self.world))
        self.world.set_block(0, -63, 0, 86, fluid=True)
        client = await self.client(complete=False)
        await self.first_batch(client)
        self.assertTrue(await self.world.set_biome_live(0, -64, 0, self.hot))
        await client.ack()
        await client.load(count=22)
        update, = self.updates(client)
        self.assertEqual(update[(0, 0)][0][1][0], self.hot)
        self.assertFalse(any(name == 'update_light' for name, _ in client.packets))
        later = await self.client('LitLater')
        self.assertEqual(self.map_sections(later, (0, 0))[0][:2], (1, 1))
        self.assertEqual(self.map_sections(later, (0, 0))[0][3][0], self.hot)

    async def test_concurrent_updates_sample_latest_state_under_the_send_lock(self):
        client = await self.client()
        lock = self.player().connection._send_lock
        async with lock:
            old = asyncio.create_task(self.world.set_biome_live(0, 64, 0, self.hot))
            await wait_until(lambda: self.world.get_biome(0, 64, 0) == self.hot)
            new = asyncio.create_task(self.world.set_biome_live(0, 64, 0, self.cold))
            await wait_until(lambda: self.world.get_biome(0, 64, 0) == self.cold)
        self.assertEqual(await asyncio.gather(old, new), [True, True])
        await client.barrier()
        self.assertEqual([row[(0, 0)][8][1][0] for row in self.updates(client)], [self.cold]*2)

    async def test_waiting_publication_cannot_send_into_a_reset_view(self):
        client = await self.client()
        handler = self.player()._handler
        async with handler.conn._send_lock:
            update = asyncio.create_task(self.world.set_biome_live(0, 64, 0, self.hot))
            await wait_until(lambda: self.world.get_biome(0, 64, 0) == self.hot)
            respawn = asyncio.create_task(handler.reload_world((300.5, 64., 300.5), (0., 0.)))
            await wait_until(lambda: handler._chunk_reload)
        await asyncio.gather(update, respawn)
        await client.until('respawn')
        await client.load()
        await client.barrier()
        self.assertFalse(self.updates(client))
        self.assertFalse(handler.has_chunk(0, 0))

    async def test_cancelled_publication_can_send_current_palette_on_retry(self):
        client = await self.client()
        async with self.player().connection._send_lock:
            update = asyncio.create_task(self.world.set_biome_live(0, 64, 0, self.hot))
            await wait_until(lambda: self.world.get_biome(0, 64, 0) == self.hot)
            update.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await update
        await self.world.publish_biomes(((0, 0),))
        await client.barrier()
        update, = self.updates(client)
        self.assertEqual(update[(0, 0)][8][1][0], self.hot)

    async def test_unloaded_and_oversized_batches_do_not_generate_chunks(self):
        class UnavailableGenerator:
            def generate(self, *args):
                raise AssertionError('live publication must never generate terrain')

        ungenerated = self.server.create_instance('ungenerated', UnavailableGenerator())
        await ungenerated.publish_biomes(((0, 0),))
        with self.assertRaises(ValueError):
            await ungenerated.publish_biomes(((i, 0) for i in range(MAX_CHUNK_BIOME_ROWS+1)))
        with self.assertRaises(ValueError):
            await ungenerated.set_biome_live(16*(1 << 31), 0, 0, self.hot)
