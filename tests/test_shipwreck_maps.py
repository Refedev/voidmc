"""Shipwreck map loot must not abort the chunk ACK handler."""
import asyncio
import unittest
from unittest.mock import patch

from mcserver import Server, ServerConfig, VanillaPreset
from mcserver.protocol.packets.protocol_extra import ClientboundMapItemData
from mcserver.world import structures
from test_framework import Client


class ShipwreckMapTests(unittest.IsolatedAsyncioTestCase):
    # A naturally generated shipwreck in seed 42, not a synthetic container.
    anchor = (60, 62, 1491)
    chunk = (3, 93)

    def setUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2,
                                          worker_cores=6, chunk_workers=4))
        self.addAsyncCleanup(self.server.shutdown)
        self.runtime = VanillaPreset.creative(seed=42, structures=True).install(
            self.server, create_demo_zombie=False)
        self.world = self.runtime.lobby
        self.population = self.server.require_service('villages')
        self.special = self.server.require_service('special_items')
        self.containers = self.server.require_service('containers')
        self.item_id = self.containers.inventory.data.item_id
        self.assertIn((*self.anchor, 'shipwreck_map'),
                      structures.chests_in_chunk(self.world.generator, *self.chunk))

    def loot(self):
        chest = self.containers._blocks[(self.world, *self.anchor)]
        return [stack for stack in chest.items if stack is not None]

    async def test_tcp_confirmed_shipwreck_does_not_interrupt_following_batches(self):
        self.world.spawn = (60.5, 90., 1491.5)
        await self.runtime.prepare()
        listener = await self.server.start()
        client = await Client.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        with patch.object(self.special, '_render_map_strips', side_effect=AssertionError('eager render')):
            await client.configure('Shipwreck')
            chunks, batches, _ = await client.load()
            player = next(iter(self.world.players))
            await asyncio.wait_for(asyncio.shield(player._handler._chunk_task), 5)
            self.assertEqual(len(chunks), 25)
            self.assertGreater(len(batches), 1)
            self.assertTrue(player.has_chunk(*self.chunk))
            self.assertFalse(player.connection.closing)
            loot = self.loot()
            self.assertIn(self.item_id('compass'), [item.item_id for item in loot])
            maps = [item for item in loot if item.item_id == self.item_id('filled_map')]
            self.assertEqual([item.map_id for item in maps], [0])
            record = self.special._maps[0]
            self.assertEqual((record.dimension, record.center_x, record.center_z, record.scale),
                             (self.world.encoder.dimension, 64, 1600, 1))
            self.assertIsNone(record.colors)
            await self.population.populate_chunk(self.world, *self.chunk)
            self.assertEqual(self.loot(), loot)
            self.assertEqual(len(self.special._maps), 1)
        with patch.object(type(self.world), '_generate', side_effect=AssertionError('uncached terrain')):
            self.assertTrue(await self.special.send_map_data(player, maps[0].map_id))
        async with asyncio.timeout(3):
            while True:
                packet_id, reader = await client.recv()
                if packet_id == ClientboundMapItemData.ID:
                    break
        self.assertEqual((reader.read_varint(), reader.read_byte()), (record.map_id, 1))
        self.assertEqual(len(record.colors), 128 * 128)
        self.assertTrue(any(record.colors))
        self.assertFalse(any(record.colors[-128:]))
        self.assertTrue(reader.read_rest().endswith(record.colors))

    async def test_exhausted_map_budget_preserves_compass_and_usable_empty_map(self):
        self.special.max_maps = 1
        self.assertEqual(self.special.allocate_map(self.world, -100, -200), 0)
        await self.population.populate_chunk(self.world, *self.chunk)
        self.assertEqual(len(self.special._maps), 1)
        self.assert_empty_map_loot()

    async def test_without_special_items_never_invents_a_map_id(self):
        await self.runtime.handles['special_items'].aclose()
        await self.population.populate_chunk(self.world, *self.chunk)
        self.assert_empty_map_loot()

    def assert_empty_map_loot(self):
        ids = [item.item_id for item in self.loot()]
        self.assertIn(self.item_id('map'), ids)
        self.assertNotIn(self.item_id('filled_map'), ids)
        self.assertIn(self.item_id('compass'), ids)
