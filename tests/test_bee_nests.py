"""Natural nests, live world edits and bounded bee groups."""
import random
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcserver import LandscapeGenerator, Server, ServerConfig
from mcserver.events import PlayerViewEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.wildlife import WildlifeSpawningModule


class NestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.generator = LandscapeGenerator(42)
        self.world = self.server.create_instance('grove', self.generator)
        self.entities = LivingEntitiesModule(auto_tick=False)
        self.server.install(self.entities)
        self.wildlife = WildlifeSpawningModule(self.entities, self.world, auto_tick=False,
                                               random_source=random.Random(42))
        self.server.install(self.wildlife)

    async def asyncTearDown(self):
        await self.server.shutdown()

    async def test_cherry_nests_attach_to_real_trunk_without_replacing_log(self):
        g = self.generator
        for x, y, z, dz in ((-1597, 85, -2036, -1), (-1620, 82, -2172, -1), (-1629, 82, -2147, 1)):
            cx, cz = x >> 4, z >> 4
            chunk = g.generate(cx, cz, self.world.encoder)
            nest = (x, y, z + dz)
            self.assertEqual(g.bee_nests_in_chunk(cx, cz), [nest])
            self.assertEqual(chunk.get_block(x & 15, y, z & 15), g.materials['cherry_log'])
            self.assertEqual(self.world.get_block(x, y, z), g.materials['cherry_log'])
            state = chunk.get_block(x & 15, y, (z + dz) & 15)
            self.assertEqual(self.world.get_block(*nest), state)
            self.assertEqual(state, g.materials['bee_nest_n' if dz == -1 else 'bee_nest_s'])

    async def test_removed_nest_and_blocked_entrance_do_not_spawn_bees(self):
        world = self.world
        self.assertTrue(world.set_block(-1597, 85, -2037, 0))
        stone = interaction_data().by_name['stone'].default
        self.assertTrue(world.set_block(-1620, 82, -2174, stone))
        for cx, cz in ((-100, -128), (-102, -136)):
            self.assertTrue(self.generator.bee_nests_in_chunk(cx, cz))
            self.assertEqual(self.wildlife._spawn_nests_in_chunk(world, cx, cz, 0), 0)
        self.assertFalse(self.entities.entities)

    async def test_bees_use_free_cells_and_do_not_overlap_or_repeat(self):
        world = self.world
        self.entities.create(world, 'bee', (-1596.5, 85.125, -2037.5))
        world.set_block(-1598, 85, -2038, interaction_data().by_name['stone'].default)
        self.assertEqual(self.wildlife._spawn_nests_in_chunk(world, -100, -128, 1), 1)
        bee, = self.wildlife._owned
        self.assertEqual(bee.position, (-1595.5, 85.125, -2037.5))
        self.assertEqual(self.wildlife._spawn_nests_in_chunk(world, -100, -128, 2), 0)

    async def test_no_room_does_not_permanently_skip_a_nest(self):
        wildlife = self.wildlife
        self.assertEqual(wildlife._spawn_nests_in_chunk(self.world, -100, -128, wildlife.max_land + 8), 0)
        self.assertGreater(wildlife._spawn_nests_in_chunk(self.world, -100, -128, 0), 0)

    async def test_batch_counts_land_animals_once_and_limits_final_group(self):
        wildlife = self.wildlife
        wildlife.max_land = 1
        for i in range(6):
            self.entities.create(self.world, 'rabbit', (i+0.5, 80., 0.5))
        player = SimpleNamespace(instance=self.world, game_mode=0)
        event = PlayerViewEvent(player, ((-100, -128), (-102, -136)))
        with patch.object(wildlife, '_try_land_pack', return_value=0), \
             patch.object(wildlife, '_try_aquatic_pack', return_value=0):
            await wildlife._on_view(event)
        self.assertEqual(wildlife._counts(self.world)['land'], wildlife.max_land + 8)
        self.assertEqual(len(wildlife._owned), 3)
        self.assertTrue(all(e.kind.name == 'bee' for e in wildlife._owned))
