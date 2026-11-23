"""Real TCP: decorated terrain and native biome palette widths."""
import asyncio
import struct
import unittest

from mcserver import LandscapeGenerator, Server, ServerConfig
from mcserver.protocol.buffer import PacketReader, encode_varint
from mcserver.protocol.packet_ids import PACKET_NAMES
from test_framework import Client
from tools.fake_client import parse_chunk


def section_data(raw):
    r = PacketReader(raw)
    x, z = r.read_int(), r.read_int()
    for _ in range(r.read_varint()):
        r.read_varint()
        r.read_bytes(r.read_varint() * 8)
    return (x, z), r.read_byte_array()


def section_biomes(raw, sections=24):
    key, raw_sections = section_data(raw)
    data = PacketReader(raw_sections)
    result = []
    for _ in range(sections):
        nonair, fluids = data.read_short(), data.read_short()
        block_bits = data.read_ubyte()
        if not block_bits:
            data.read_varint()
        else:
            if block_bits <= 8:
                for _ in range(data.read_varint()):
                    data.read_varint()
            per_word = 64 // block_bits
            data.read_bytes((4096 + per_word - 1) // per_word * 8)
        biome_bits = data.read_ubyte()
        if not biome_bits:
            values = [data.read_varint()] * 64
        else:
            palette = ([data.read_varint() for _ in range(data.read_varint())]
                       if biome_bits <= 3 else None)
            values = []
            per_word = 64 // biome_bits
            for _ in range((64 + per_word - 1) // per_word):
                word = struct.unpack('>Q', data.read_bytes(8))[0]
                for offset in range(per_word):
                    value = word >> (offset * biome_bits) & ((1 << biome_bits) - 1)
                    values.append(palette[value] if palette is not None else value)
            values = values[:64]
        result.append((nonair, fluids, biome_bits, values))
    if data.remaining():
        raise AssertionError('trailing section bytes')
    return key, result


class TerrainTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0,
                                          view_distance=2, chunk_batch_size=3))
        self.generator = LandscapeGenerator(42)
        self.world = self.server.create_instance('terrain', self.generator,
                                                  spawn=self.generator.spawn())
        self.server.default_instance = self.world
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections)
        self.assertFalse(self.server._tasks)
        self.assertFalse(self.world.players)

    async def load(self, name, inspect_chunk=None):
        client = await Client.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        chunks, in_batch = {}, 0
        while len(chunks) < 25 or in_batch:
            packet_id, reader = await asyncio.wait_for(client.recv(), 3)
            packet = PACKET_NAMES['play']['clientbound'].get(packet_id)
            if packet == 'position':
                await client.send(0, encode_varint(reader.read_varint()))
            elif packet == 'map_chunk':
                raw = reader.read_rest()
                parsed = parse_chunk(PacketReader(raw), 24)
                key, sections = section_biomes(raw)
                if inspect_chunk is not None:inspect_chunk(key,raw)
                self.assertEqual(key, (parsed['x'], parsed['z']))
                self.assertEqual(parsed['nonair'], sum(s[0] for s in sections))
                chunks[key] = sections
                in_batch += 1
            elif packet == 'chunk_batch_finished':
                self.assertEqual(reader.read_varint(), in_batch)
                self.assertLessEqual(in_batch, 3)
                in_batch = 0
                await client.ack()
        return chunks

    async def test_cave_and_subsequent_fill_reach_new_viewer(self):
        encoder = self.world.encoder
        solid = LandscapeGenerator(42,caves=False)
        pos = next((x,y,z) for z in range(-32,32) for x in range(-32,32)
                   for y in range(-5,5) if self.generator.get_block(x,y,z,encoder)==0)
        x,y,z = pos
        self.assertNotEqual(solid.get_block(x,y,z,encoder),0)
        seen = []
        def inspect(key,raw):
            if key != (x//16,z//16):return
            _, data = section_data(raw)
            seen.append(encoder.decode_chunk(data).get_block(x%16,y,z%16))
        await self.load('Caver',inspect)
        self.assertTrue(self.world.set_block(x,y,z,self.generator.materials['stone']))
        await self.load('Later',inspect)
        self.assertEqual(seen,[0,self.generator.materials['stone']])

    async def test_decorated_biomes_and_fluid_counts_over_tcp(self):
        chunks = await self.load('Terrain')
        seen, fluids = set(), 0
        for (cx, cz), sections in chunks.items():
            expected = [self.generator.get_biome(cx * 16 + i % 4 * 4 + 2, 0,
                        cz * 16 + (i // 4) % 4 * 4 + 2, self.world.encoder)
                        for i in range(64)]
            for nonair, wet, bits, biomes in sections:
                self.assertEqual(biomes, expected)
                self.assertTrue(0 <= wet <= 4096 and 0 <= nonair <= 4096)
                seen.update(biomes)
                fluids += wet
        self.assertTrue(seen - {self.world.encoder.biome_id})
        self.assertGreater(fluids, 0)

    async def test_rock_seam_survives_chunk_cache_and_block_edit_over_tcp(self):
        positions = {(-1, -2): (-5, 64, -17), (-1, -1): (-5, 66, -15)}
        seen = {}
        encoder = self.world.encoder

        def inspect(key, raw):
            if key not in positions:
                return
            x, y, z = positions[key]
            _, data = section_data(raw)
            seen[key] = encoder.decode_chunk(data).get_block(x % 16, y, z % 16)

        first = await self.load('ShoreRock', inspect)
        north = self.generator.materials['andesite']
        self.assertEqual(seen, {(-1, -2): north, (-1, -1): self.generator.materials['diorite']})
        self.assertTrue(self.world.set_block(-5, 66, -15, 0))
        second = await self.load('LaterRock', inspect)
        self.assertEqual(seen, {(-1, -2): north, (-1, -1): 0})
        self.assertEqual([row[1] for row in first[-1, -1]], [row[1] for row in second[-1, -1]])

    async def test_teleport_coordinates_and_chunk_stream_follow_dry_spawn(self):
        spawn = self.world.spawn = self.generator.find_dry_spawn(self.world.encoder)
        client = await Client.open(self.port)
        self.clients.append(client)
        await client.configure('Shore')
        async with asyncio.timeout(6):
            while True:
                pid, reader = await client.recv()
                if PACKET_NAMES['play']['clientbound'].get(pid) == 'position':
                    teleport_id = reader.read_varint()
                    position = tuple(reader.read_double() for _ in range(3))
                    break
        self.assertEqual(position, spawn)
        await client.send(0, encode_varint(teleport_id))
        chunks, _, _ = await client.load()
        center = int(spawn[0] // 16), int(spawn[2] // 16)
        self.assertEqual((chunks[0]['x'], chunks[0]['z']), center)
        self.assertGreater(sum(chunk['nonair'] for chunk in chunks), 0)

    async def test_direct_seven_bit_biomes_survive_block_edits_and_new_viewers(self):
        for index, biome in enumerate((1, 2, 3, 4, 5, 6, 7, 8, 64)):
            self.world.set_biome(index % 4 * 4, -64, index // 4 * 4, biome)
        self.world.chunk(0, 0)  # Populate the bounded snapshot/frame source.
        self.assertTrue(self.world.set_block(0, -63, 0, 2))
        chunks = await self.load('First')
        first = chunks[(0, 0)][0]
        self.assertEqual(first[2], 7)
        self.assertEqual(first[3][:9], [1, 2, 3, 4, 5, 6, 7, 8, 64])
        forest = self.world.encoder.biome_ids['minecraft:forest']
        self.world.set_biome(0, -64, 0, forest)
        self.world.invalidate()
        later = (await self.load('Later'))[(0, 0)][0]
        self.assertEqual(later[2], 7)
        self.assertEqual(later[3][:9], [forest, 2, 3, 4, 5, 6, 7, 8, 64])
