"""Structure discovery, lifetime and local spawner behaviour."""
import asyncio
import gc
import unittest
import weakref
from unittest.mock import Mock, patch

from mcserver import Server, ServerConfig, VanillaPreset
from mcserver.events import PlayerPositionEvent
from mcserver.interaction_data import interaction_data
from mcserver.world import nether_fortress, structures
from mcserver.world.landscape import LandscapeGenerator
from mcserver.world.nether import NetherGenerator
from test_framework import Client


class StructureCacheTests(unittest.TestCase):
    def test_fortress_locate_and_unrelated_queries_do_not_construct_blocks(self):
        gen = NetherGenerator(42)
        with patch.object(nether_fortress, '_region_fortress', side_effect=AssertionError('built blocks')):
            center = nether_fortress.nearest_fortress(gen, 0, 0)
            self.assertIsNotNone(center)
            self.assertIsNone(nether_fortress.block_at(gen, 0, 58, 0))
            self.assertIsNone(nether_fortress.block_at(gen, center[0], 80, center[2]))
            self.assertEqual(nether_fortress.population_in_chunk(gen, 0, 0), ((), (), ()))
            nether_fortress.decorate_chunk(gen, None, 0, 0)

    def test_fortress_lookup_bounds_match_packed_blocks_in_both_coordinate_signs(self):
        gen = NetherGenerator(42)
        for rx, rz in ((0, 0), (-2, -1)):
            with self.subTest(rx=rx, rz=rz):
                entry = nether_fortress._region_fortress(gen.seed, rx, rz)
                self.assertIsNotNone(entry)
                coords = tuple(zip(*entry.blocks))
                self.assertEqual(entry.bbox, tuple(map(min, coords)) + tuple(map(max, coords)))
                for pos in entry.blocks:
                    self.assertEqual(nether_fortress.block_at(gen, *pos), entry.blocks[pos])

    def test_structure_queries_release_generator_and_samples(self):
        gen = LandscapeGenerator(42)
        source = weakref.ref(gen)
        self.assertTrue(structures.chests_in_chunk(gen, 3, 93))
        for kind in ('dungeon', 'shipwreck', 'village'):
            structures.nearest_structure(gen, 0, 0, kind, max_radius_regions=1)
        self.assertIsNotNone(gen._samples)
        del gen
        gc.collect()
        self.assertIsNone(source())
        self.assertTrue(structures.chests_in_chunk(LandscapeGenerator(42), 3, 93))

    def test_combined_lookup_preserves_each_table_across_chunk_edges(self):
        for mod, gen, centers in (
            (structures, LandscapeGenerator(42), ((-24, -6), (4, 0), (3, 93))),
            (nether_fortress, NetherGenerator(42, structures=True), ((7, 3), (-23, -9))),
        ):
            for cx, cz in centers:
                self.assertTrue(any(mod.population_in_chunk(gen, cx, cz)))
                for x in range(cx - 2, cx + 3):
                    for z in range(cz - 2, cz + 3):
                        self.assertEqual(mod.population_in_chunk(gen, x, z), (
                            mod.chests_in_chunk(gen, x, z), mod.spawners_in_chunk(gen, x, z),
                            mod.spawns_in_chunk(gen, x, z)), (x, z))


class PopulationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        self.addAsyncCleanup(self.server.shutdown)
        self.runtime = VanillaPreset.creative(seed=42, structures=True).install(
            self.server, create_demo_zombie=False)
        self.world = self.runtime.lobby
        self.villages = self.server.require_service('villages')

    async def test_empty_chunks_do_not_evict_outpost_or_duplicate_pillagers(self):
        pop = self.villages
        pop.max_chunks = 16
        self.assertEqual(await pop.populate_chunk(self.world, -24, -6), 5)
        first = set(pop._owned)
        for x in range(5, 21):
            self.assertFalse(any(structures.population_in_chunk(self.world.generator, x, 0)))
            await pop.populate_chunk(self.world, x, 0)
        self.assertEqual(len(pop._populated), 1)
        self.assertEqual(await pop.populate_chunk(self.world, -24, -6), 0)
        self.assertEqual(pop._owned, first)

    async def test_spawner_eviction_and_rediscovery_leave_chest_alone(self):
        pop = self.villages
        pop.max_spawners = 1
        await pop.populate_chunk(self.world, -12, 12)
        await pop.populate_chunk(self.world, -9, -2)
        self.assertEqual(list(pop._spawners), [(self.world.name, -9, -2)])
        with patch.object(pop, '_populate_chest', side_effect=AssertionError('loot rerolled')):
            await pop.populate_chunk(self.world, -12, 12)
        self.assertEqual(pop._spawner_count, 1)
        self.assertEqual(list(pop._spawners), [(self.world.name, -12, 12)])
        self.assertIsNone(pop._worker)
        with patch.object(type(self.world), 'get_block', side_effect=AssertionError('idle read')):
            self.assertEqual(await pop.tick_spawners(), 0)

    async def test_tcp_dungeon_activation_spectator_and_leave(self):
        pop = self.villages
        self.world.spawn = (65.5, 0., 10.5)
        await self.runtime.prepare()
        listener = await self.server.start()
        client = await Client.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure('Dungeon')
        await client.load()
        player = next(iter(self.world.players))
        await asyncio.wait_for(asyncio.shield(player._handler._chunk_task), 5)
        self.assertTrue(player.has_chunk(4, 0))
        self.assertIsNotNone(pop._worker)
        await player.set_game_mode(3)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertIsNone(pop._worker)
        with patch.object(type(self.world), 'get_block', side_effect=AssertionError('spectator read')):
            self.assertEqual(await pop.tick_spawners(), 0)
        await player.set_game_mode(1)
        self.assertIsNotNone(pop._worker)
        await client.close()
        async with asyncio.timeout(4):
            while self.world.players or pop._worker is not None:
                await asyncio.sleep(.01)

    async def test_shared_spawner_requires_view_clearance_and_respects_local_cap(self):
        pop, world = self.villages, self.world
        await pop.populate_chunk(world, 4, 0)
        await pop.populate_chunk(world, -12, 12)
        self.assertEqual(world.get_block(64, 0, 10), pop._spawner_id)
        players = [Mock(instance=world, game_mode=1, position=(63.5, 0., 10.5)) for _ in range(2)]
        for p in players:
            p.connection.closing = False
            p.connection.play_joined = True
            p.has_chunk.return_value = False
            world.players.add(p)
        try:
            with patch.object(type(world), 'get_block', side_effect=AssertionError('unconfirmed read')):
                self.assertEqual(await pop.tick_spawners(), 0)
            for p in players:
                p.has_chunk.return_value = True
                p.position = (63.5, 20., 10.5)
            pop._on_position(PlayerPositionEvent(players[0]))
            self.assertIsNone(pop._worker)
            for p in players:
                p.position = (63.5, 0., 10.5)
            pop._on_position(PlayerPositionEvent(players[0]))
            self.assertIsNotNone(pop._worker)
            pop.rng = Mock()
            pop.rng.randint.return_value = 2
            pop.rng.uniform.return_value = 1.
            world.set_block(65, 1, 11, interaction_data().by_name['stone'].default)
            self.assertEqual(await pop.tick_spawners(), 0)
            pop.rng.randint.assert_called_once()
            world.set_block(65, 1, 11, 0)
            blocker = pop.entities.create(world, 'cow', (65.5, 0., 11.5))
            self.assertEqual(await pop.tick_spawners(), 0)
            pop.entities._retire(blocker)
            for i in range(5):
                pop.entities.create(world, 'zombie', (60.5 + i, 0., 9.5))
            with patch.object(pop.entities, 'refresh'):
                self.assertEqual(await pop.tick_spawners(), 1)
                self.assertEqual(await pop.tick_spawners(), 0)
            world.set_block(64, 0, 10, 0)
            self.assertEqual(await pop.tick_spawners(), 0)
            self.assertNotIn((world.name, 4, 0), pop._spawners)
            self.assertEqual(pop._spawner_count, 1)
        finally:
            world.players.difference_update(players)
