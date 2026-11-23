"""First-send maps, live light and in-flight block repair over actual TCP."""
import asyncio
import unittest

from mcserver import PlayerLoginEvent, PlatformGenerator, Server, ServerConfig
from mcserver.modules.block_interaction import broadcast_changes
from mcserver.modules.lighting import LightingModule
from mcserver.protocol.buffer import PacketReader, encode_varint
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.gameplay import read_position
from mcserver.protocol.packets.play import PlayDisconnect
from test_framework import Client
from test_lighting_data import state
from light_helpers import heightmaps, level, light_layers
from tools.fake_client import parse_chunk


def chunk_fields(raw):
    summary = parse_chunk(PacketReader(raw), 24)
    reader = PacketReader(raw)
    key = reader.read_int(), reader.read_int()
    first = reader.pos
    for _ in range(reader.read_varint()):
        reader.read_varint()
        reader.read_bytes(reader.read_varint() * 8)
    maps = heightmaps(raw[first:reader.pos])
    sections = reader.read_byte_array()
    if reader.read_varint():
        raise AssertionError('unexpected block entity')
    lights = light_layers(reader.read_rest())
    return key, (maps, lights, sections), summary


class LightingTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=3))
        self.world = self.server.create_instance('world', PlatformGenerator(radius=4))
        self.server.default_instance = self.world
        self.module = LightingModule(self.world, coalesce_delay=.001)
        self.handle = self.server.install(self.module)
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]
        self.clients, self.updates, self.changes = [], [], []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections)
        self.assertFalse(self.server._tasks)
        self.assertIsNone(self.module._worker)
        self.assertFalse(self.module._pending)

    async def client(self, name='Light'):
        client = await Client.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        return client

    async def receive(self, client, chunks):
        packet_id, reader = await asyncio.wait_for(client.recv(), 5)
        name = PACKET_NAMES['play']['clientbound'].get(packet_id)
        if name == 'position':
            await client.send(0, encode_varint(reader.read_varint()))
        elif name == 'map_chunk':
            key, fields, _ = chunk_fields(reader.read_rest())
            chunks[key] = fields
        elif name == 'update_light':
            key = reader.read_varint(), reader.read_varint()
            self.updates.append((key, light_layers(reader.read_rest())))
        elif name == 'block_change':
            self.changes.append((read_position(reader), reader.read_varint()))
        return name, reader

    async def first_batch(self, client):
        chunks = {}
        while True:
            name, reader = await self.receive(client, chunks)
            if name == 'chunk_batch_finished':
                self.assertEqual(reader.read_varint(), 3)
                self.assertEqual(len(chunks), 3)
                return chunks

    async def load(self, client, chunks=None):
        chunks = {} if chunks is None else chunks
        in_batch = 0
        while len(chunks) < 25 or in_batch:
            name, reader = await self.receive(client, chunks)
            if name == 'map_chunk':
                in_batch += 1
            elif name == 'chunk_batch_finished':
                self.assertEqual(reader.read_varint(), in_batch)
                self.assertLessEqual(in_batch, 3)
                in_batch = 0
                await client.ack()
        return chunks

    async def center_light(self, client, expected):
        while True:
            for key, (_, block) in reversed(self.updates):
                if key == (0, 0) and level(block, 0, 64, 0) == expected:
                    return
            await self.receive(client, {})

    async def test_first_send_contains_real_shadow_and_native_heightmap_fields(self):
        chunks = await self.load(await self.client())
        maps, (sky, block), _ = chunks[(0, 0)]
        self.assertEqual(set(maps), {1, 4, 5})
        self.assertEqual(maps[1][0], 128)
        self.assertEqual(level(sky, 0, 0, 0), 10)
        self.assertEqual(level(sky, 0, 63, 0), 0)
        self.assertEqual(level(sky, 0, 64, 0), 15)
        self.assertTrue(all(row is None for row in block))

    async def test_live_torch_add_remove_and_instance_isolation(self):
        other = self.server.create_instance('other')
        self.server.events.on(PlayerLoginEvent, lambda event:
            setattr(event, 'instance', other) if event.player.username == 'Other' else None)
        client = await self.client()
        await self.load(client)
        isolated = await self.client('Other')
        await self.load(isolated)
        torch = state('torch')
        self.world.set_block(0, 64, 0, torch)
        await broadcast_changes(self.world, {(0, 64, 0): torch})
        await self.center_light(client, 14)
        self.world.set_block(0, 64, 0, 0)
        await broadcast_changes(self.world, {(0, 64, 0): 0})
        await self.center_light(client, 0)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(isolated.recv(), .05)
        self.assertIn(((0, 64, 0), torch), self.changes)
        self.assertIn(((0, 64, 0), 0), self.changes)

    async def test_edit_between_chunk_frame_and_ack_repairs_block_then_light(self):
        client = await self.client()
        chunks = await self.first_batch(client)
        torch = state('torch')
        player = next(iter(self.world.players))
        self.assertFalse(player.has_chunk(0, 0))
        self.world.set_block(0, 64, 0, torch)
        await broadcast_changes(self.world, {(0, 64, 0): torch})
        self.assertEqual(len(player._handler._pending_block_updates), 1)
        await client.ack()
        await self.load(client, chunks)
        await self.center_light(client, 14)
        self.assertIn(((0, 64, 0), torch), self.changes)
        self.assertIsNone(player._handler._pending_block_updates)

    async def test_inflight_block_queue_overflow_disconnects_instead_of_losing_changes(self):
        self.server.cfg.pending_block_updates = 1
        client = await self.client()
        await self.first_batch(client)
        changes = {(0, 64, 0): 1, (1, 64, 0): 1}
        self.world.set_blocks((*position, block, False) for position, block in changes.items())
        await broadcast_changes(self.world, changes)
        while True:
            packet_id, reader = await asyncio.wait_for(client.recv(), 3)
            if packet_id == PlayDisconnect.ID:
                self.assertIn(b'Pending block update limit reached', reader.read_rest())
                break
