"""World ownership, discovery and per-batch wildlife limits."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mcserver import LandscapeGenerator, Server, ServerConfig
from mcserver.events import PlayerLeaveEvent, PlayerViewEvent, PlayerWorldResetEvent
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.wildlife import WildlifeSpawningModule
from mcserver.modules.wildlife_behaviors import WildlifeBehaviorsModule
from test_survival import Clock


class WildlifeLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance('first', LandscapeGenerator(42))
        self.other = self.server.create_instance('second', LandscapeGenerator(7))
        self.entities = LivingEntitiesModule(auto_tick=False)
        self.server.install(self.entities)
        self.wildlife = WildlifeSpawningModule(self.entities, self.world, self.other)
        self.handle = self.server.install(self.wildlife)

    def install_behaviors(self):
        self.clock = Clock()
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        module = WildlifeBehaviorsModule(inventory, self.entities, auto_tick=False, clock=self.clock)
        self.server.install(module)
        return module

    async def test_hunting_and_digging_sleep_outside_acked_cells(self):
        behaviors = self.install_behaviors()
        queue = behaviors.queue
        frog = self.entities.create(self.world, 'frog', (-.25, 64., .5))
        sniffer = self.entities.create(self.world, 'sniffer', (32., 64., .5))
        behaviors.track(frog)
        behaviors.track(frog)
        behaviors.track(sniffer)
        self.assertFalse(queue.slots or behaviors._paused)
        self.assertFalse(queue.pending or queue.worker)
        self.clock.advance(900.)
        self.assertEqual(await queue.step(), 0)
        await self.entities.move(frog, (15.5, 64., .5))
        player = Mock(instance=self.world, position=(15., 64., 0.))
        player.connection.play_joined = True
        player.connection.closing = False
        player.has_chunk.side_effect = lambda x, z: (x, z) == (0, 0)
        self.world.players.add(player)
        try:
            await behaviors.on_view(PlayerViewEvent(player, ((-1, 0),)))
            self.assertFalse(queue.pending)
            await behaviors.on_view(PlayerViewEvent(player, ((0, 0),)))
            self.assertEqual(set(queue.pending), {('frog_hunt', frog)})
            prey = self.entities.create(self.world, 'slime', (16.25, 64., .5))
            remote = self.entities.create(self.other, 'slime', frog.position)
            self.clock.advance(5.)
            with patch.object(self.entities, 'refresh'), patch.object(behaviors, '_broadcast_sound'):
                self.assertEqual(await queue.step(), 1)
            self.assertIsNone(queue.error)
            self.assertFalse(self.entities.contains(prey))
            self.assertTrue(self.entities.contains(remote))
        finally:
            self.world.players.discard(player)
        self.clock.advance(5.)
        await queue.step()
        self.assertFalse(queue.pending or queue.worker)
        self.assertFalse(queue.slots or behaviors._paused)
        await self.entities.remove(frog)
        await self.entities.remove(sniffer)
        self.assertFalse(queue.slots or behaviors._paused)

    async def test_saturated_queue_does_not_partially_register_trader(self):
        behaviors = self.install_behaviors()
        queue = behaviors.queue
        queue.capacity = 1
        trader = self.entities.create(self.world, 'wandering_trader', (.5, 64., .5))
        self.assertFalse(behaviors.register_trader(trader))
        self.assertFalse(queue.pending or queue.slots or behaviors._traders)
        queue.capacity = 2
        # Off-screen wildlife must leave room for both trader deadlines.
        for i in range(8):
            behaviors.track(self.entities.create(self.world, 'frog', (128. + i * 16, 64., .5)))
        self.assertTrue(behaviors.register_trader(trader))
        self.assertEqual(len(queue.pending), 2)
        await self.entities.remove(trader)
        self.assertFalse(queue.pending or queue.slots or behaviors._traders)

    async def test_other_world_keeps_ownership_and_last_player_cleans_up_transient_mobs(self):
        wildlife = self.wildlife
        fish = await wildlife.try_spawn_species(self.world, 'cod', (-144, 60, 0))
        rabbit = await wildlife.try_spawn_species(self.world, 'rabbit', (0, 68, 0))
        squid = await wildlife.try_spawn_species(self.other, 'squid', (424, 60, 0))
        self.assertTrue(all((fish, rabbit, squid)))
        self.assertIsNone(await wildlife.try_spawn_species(self.world, 'minecraft:cod', (-144, 60, 0)))
        self.assertIsNone(await wildlife.try_spawn_species(self.world, 'cod', (0, 60, 0)))
        manual = self.entities.create(self.world, 'cod', (1., 60., 1.))
        player = SimpleNamespace(instance=self.other)
        await self.server.events.emit(PlayerWorldResetEvent(player, previous_instance=self.world))
        self.assertFalse(self.entities.contains(fish))
        self.assertEqual(wildlife._owned, {rabbit, squid})
        await self.server.events.emit(PlayerLeaveEvent(player))
        self.assertFalse(self.entities.contains(squid))
        self.assertEqual(wildlife._owned, {rabbit})
        await self.handle.aclose()
        self.assertEqual(self.entities.entities, (manual,))

    async def test_spectator_skips_scans_and_does_not_consume_first_visit(self):
        wildlife = self.wildlife
        player = SimpleNamespace(instance=self.world, game_mode=3)
        event = PlayerViewEvent(player, ((-100, -128),))
        with patch.object(wildlife, '_counts', side_effect=AssertionError('spectator scan')):
            await wildlife._on_view(event)
        self.assertFalse(wildlife._visited)
        self.assertIsNone(wildlife._worker)
        player.game_mode = 1
        with patch.object(wildlife, '_try_land_pack', return_value=0), \
             patch.object(wildlife, '_try_aquatic_pack', return_value=0):
            await wildlife._on_view(event)
            bees = set(wildlife._owned)
            self.assertTrue(bees)
            await wildlife._on_view(event)
        self.assertEqual(wildlife._owned, bees)
        self.assertEqual(len(wildlife._visited), 1)

    async def test_aquatic_groups_charge_the_correct_limit_in_one_batch(self):
        wildlife = self.wildlife
        wildlife.max_water_ambient = 0
        wildlife.max_water_creature = wildlife.max_underground_water = 1
        wildlife.random = Mock()
        wildlife.random.randint.side_effect = lambda low, high: low
        wildlife.random.random.return_value = 0.5
        player = SimpleNamespace(instance=self.world, game_mode=1, has_chunk=lambda *_: True)
        eligible = tuple((x, 0) for x in range(40) if not hash((x, 0, 42)) & 3)
        self.assertGreater(len(eligible), 2)
        # First pack is underground, second at sea level. Both reach their own cap.
        wildlife.random.randrange.return_value = 0
        with patch.object(type(self.world), 'get_block', return_value=wildlife._water_id), \
             patch.object(wildlife, '_distance_ok', return_value=True), \
             patch.object(wildlife, '_biome_name', return_value='minecraft:river'), \
             patch.object(wildlife, '_try_land_pack', return_value=0), \
             patch.object(wildlife, '_spawn_nests_in_chunk', return_value=0):
            await wildlife._on_view(PlayerViewEvent(player, eligible))
        counts = wildlife._counts(self.world)
        self.assertEqual((counts['wa'], counts['wc'], counts['uwc']), (0, 1, 1))

    async def test_repeated_water_position_never_stacks_an_entire_pack(self):
        wildlife = self.wildlife
        wildlife.max_water_ambient = wildlife.max_underground_water = 0
        wildlife.random = Mock()
        wildlife.random.randrange.return_value = 0
        wildlife.random.random.return_value = .5
        wildlife.random.randint.side_effect = lambda low, high: high
        p = SimpleNamespace(has_chunk=lambda *_: True)
        counts = wildlife._counts(self.world)
        with patch.object(type(self.world), 'get_block', return_value=wildlife._water_id), \
             patch.object(wildlife, '_distance_ok', return_value=True), \
             patch.object(wildlife, '_biome_name', return_value='minecraft:river'):
            self.assertEqual(wildlife._try_aquatic_pack(p, self.world, 32, 0, counts), 1)
            self.assertEqual(wildlife._try_aquatic_pack(p, self.world, 32, 0, counts), 0)
        self.assertEqual(counts['wc'], 1)

    async def test_submerged_mob_still_needs_headroom(self):
        wildlife = self.wildlife
        stone = wildlife._data.by_name['stone'].default
        def block(x, y, z):
            return stone if y == 61 else wildlife._water_id
        with patch.object(type(self.world), 'get_block', side_effect=block):
            self.assertFalse(wildlife._clear_space(self.world, 'drowned', (.5, 60., .5)))
            self.assertTrue(wildlife._clear_space(self.world, 'cod', (.5, 60., .5)))
