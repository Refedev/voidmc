import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from mcserver import NaturalSpawnEvent, PlayerLeaveEvent, PlayerViewEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import living_entity_types
from mcserver.modules.lighting import LightingModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.passive_spawning import PassiveSpawningModule
from mcserver.modules.sheep_grazing import SheepGrazingModule
from mcserver.protocol.buffer import PacketReader
from mcserver.world.passive_spawning import passive_spawn_data
import test_animal_products as products
import test_entities as fixtures


class Draws:
    def __init__(self, values=()):
        self.values = iter(values)

    def randrange(self, bound):
        value = next(self.values)
        if not 0 <= value < bound:
            raise AssertionError((value, bound))
        return value

    def random(self):
        return .25


class PackLottery:
    def randrange(self, bound):
        return 0

    def random(self):
        return .25

    def randint(self, low, high):
        if (low, high) == (-64, 64):
            value = 30 if not self.axis else 0
            self.axis ^= 1
            return value
        if (low, high) == (-5, 5):
            value = 2 if not self.axis else 0
            self.axis ^= 1
            return value
        return low

    def __init__(self):
        self.axis = 0

    def choice(self, values):
        return values[0]


class NativePassiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = passive_spawn_data()
        cls.native = json.loads((Path(__file__).parent/'data/passive_spawning_native.json').read_bytes())

    def test_native_floor_rules_use_raw_brightness_and_native_masks(self):
        self.assertEqual(len(self.native['placement']), 240)
        for kind, floor, light, allowed, support in self.native['placement']:
            with self.subTest(kind=kind, floor=floor, light=light):
                self.assertTrue(support)
                self.assertEqual(floor in self.data.floor[kind] and light >= self.data.min_light, allowed)
        block = interaction_data().by_name
        for name in ('water', 'lava', 'fire', 'cactus', 'stone'):
            self.assertFalse(self.data.open(block[name].default), name)
        self.assertTrue(self.data.open(0))

    def test_all_native_color_draws_and_rare_boundary(self):
        for climate, cases in self.native['colors'].items():
            for index, (common, bound, rare) in enumerate(cases):
                self.assertEqual(self.data.sheep_color(climate, Draws([index, 0])), common)
                if bound:
                    self.assertEqual(self.data.sheep_color(climate, Draws([index, bound-2])), common)
                    self.assertEqual(self.data.sheep_color(climate, Draws([index, bound-1])), rare)

    def test_full_biome_weights_keep_unsupported_lottery_slots(self):
        plains = self.data.biomes['minecraft:plains']
        chosen = [plains.choose(Draws([roll])) for roll in range(46)]
        self.assertEqual(chosen.count(None), 6)
        self.assertEqual({pack.kind for pack in chosen if pack}, {'pig', 'cow', 'chicken', 'sheep'})
        self.assertIn('horse', self.data.category_members)
        self.assertNotIn('minecraft:desert', self.data.biomes)


class PassiveSpawningTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.EntityStoreTests.asyncTearDown
    player = fixtures.EntityStoreTests.player

    async def asyncSetUp(self):
        await fixtures.EntityStoreTests.asyncSetUp(self)
        self.blocks = interaction_data().by_name
        self.world.generator.radius = 64
        self.world.generator.state = self.blocks['grass_block'].default
        self.light = LightingModule(self.world, self.other)
        self.light_handle = self.server.install(self.light)
        self.spawner = PassiveSpawningModule(self.module, self.light, self.world, auto_tick=False,
                                             groups=1, max_entities=4, random_source=PackLottery())
        self.spawn_handle = self.server.install(self.spawner)

    async def test_exposed_night_accepts_native_raw_light(self):
        p = await self.player()
        self.world.time_of_day = 18000
        sheep = await self.spawner.try_spawn(p, (30, 64, 0))
        self.assertEqual((sheep.kind.name, sheep.position, sheep.health), ('sheep', (30.5, 64., .5), 8.))
        self.assertFalse(self.spawner._reserved)

    async def test_raw_light_threshold_can_be_met_by_block_light(self):
        p = await self.player()
        with patch.object(self.light, 'levels', return_value=(8, 8)):
            self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        with patch.object(self.light, 'levels', return_value=(0, 9)):
            self.assertIsNotNone(await self.spawner.try_spawn(p, (30, 64, 0)))

    async def test_other_biomes_and_unsupported_rolls_do_not_spawn(self):
        p = await self.player()
        self.spawner.random = Draws([45])
        with patch.object(self.light, 'levels', side_effect=AssertionError('unexpected lighting')):
            self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
            self.world.set_biome(30, 64, 0, self.world.encoder.biome_ids['minecraft:desert'])
            self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        self.assertFalse(self.module.entities)

    async def test_mushroom_fields_require_native_mycelium(self):
        p = await self.player()
        self.world.set_biome(30, 64, 0, self.world.encoder.biome_ids['minecraft:mushroom_fields'])
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        self.world.set_block(30, 63, 0, self.blocks['mycelium'].default)
        moo = await self.spawner.try_spawn(p, (30, 64, 0))
        self.assertEqual(moo.kind.name, 'mooshroom')

    async def test_water_and_real_aabb_obstruction_reject(self):
        p = await self.player()
        self.world.set_block(30, 64, 0, self.blocks['water'].default, fluid=True)
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        self.world.set_block(30, 64, 0, 0)
        placed = self.module.create(self.world, 'zombie', (30.5, 64., .5))
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        await self.module.remove(placed)
        self.assertIsNotNone(await self.spawner.try_spawn(p, (30, 64, 0)))

    async def test_unacked_spectator_distance_and_world_spawn_guards(self):
        p = await self.player(ack=False)
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        p._handler._confirmed_center = (0, 0)
        p._handler._confirmed_radius = 2
        p.game_mode = 3
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        p.game_mode = 1
        self.assertIsNone(await self.spawner.try_spawn(p, (24, 64, 0)))
        self.world.spawn = (30.5, 64., .5)
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        self.world.spawn = (.5, 64., .5)
        p._handler.x = -110.
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        p._handler.x = .5
        self.assertIsNotNone(await self.spawner.try_spawn(p, (30, 64, 0)))

    async def test_manual_native_category_occupants_fill_local_budget(self):
        self.spawner.max_per_instance = 1
        p = await self.player()
        horse = self.module.create(self.world, 'horse', (3.5, 64., .5))
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        await self.module.remove(horse)
        self.assertIsNotNone(await self.spawner.try_spawn(p, (30, 64, 0)))

    async def test_changed_ground_or_biome_in_spawn_hook_is_rejected(self):
        p = await self.player()
        off = self.server.events.on(NaturalSpawnEvent, lambda e: self.world.set_block(30, 63, 0, 1) and None)
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        off()
        self.world.set_block(30, 63, 0, self.blocks['grass_block'].default)
        self.server.events.on(NaturalSpawnEvent, lambda e: self.world.set_biome(
            30, 64, 0, self.world.encoder.biome_ids['minecraft:desert']) and None)
        self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        self.assertFalse(self.module.entities or self.spawner._reserved)

    async def test_pending_slot_blocks_competing_commits_and_recovers_after_cancel(self):
        p = await self.player()
        self.spawner.max_entities = 1
        entered = asyncio.Event()
        block = asyncio.Event()

        async def wait(event):
            entered.set()
            await block.wait()

        off = self.server.events.on(NaturalSpawnEvent, wait)
        task = asyncio.create_task(self.spawner.try_spawn(p, (30, 64, 0)))
        try:
            await asyncio.wait_for(entered.wait(), 2.)
            self.assertIsNone(await self.spawner.try_spawn(p, (-30, 64, 0)))
            self.assertEqual(self.spawner._pending, 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            off()
        self.assertFalse(self.spawner._pending or self.spawner._reserved or self.module.entities)
        self.assertIsNotNone(await self.spawner.try_spawn(p, (-30, 64, 0)))

    async def test_provider_closes_reentrantly_during_prepare(self):
        p = await self.player()
        self.server.events.on(NaturalSpawnEvent, lambda event: self.light_handle.aclose())
        async with asyncio.timeout(2):
            self.assertIsNone(await self.spawner.try_spawn(p, (30, 64, 0)))
        self.assertTrue(self.spawn_handle._closed)
        self.assertFalse(self.spawner._pending or self.spawner._reserved or self.module.entities)

    async def test_pack_uses_surface_through_plants_and_leaves_and_shared_species(self):
        p = await self.player()
        self.world.set_block(30, 64, 0, self.blocks['short_grass'].default)
        self.world.set_block(30, 68, 0, self.blocks['oak_leaves'].default)
        count = await self.spawner.tick()
        self.assertEqual(count, 4)
        self.assertEqual({e.kind.name for e in self.spawner._owned}, {'sheep'})
        self.assertEqual({e.position for e in self.spawner._owned}, {(x+.5, 64., .5) for x in (30, 32, 34, 36)})
        self.assertTrue(p.has_chunk(2, 0))

    async def test_zero_budget_does_not_create_worker(self):
        self.spawner.auto_tick = True
        self.spawner.max_entities = 0
        p = await self.player()
        await self.server.events.emit(PlayerViewEvent(p))
        self.assertIsNone(self.spawner._worker)
        self.assertEqual(await self.spawner.tick(), 0)

    async def test_worker_stops_when_population_fills_then_resumes_and_stops_on_leave(self):
        self.spawner.auto_tick = True
        self.spawner.max_entities = 1
        p = await self.player(ack=False)
        await self.server.events.emit(PlayerViewEvent(p))
        self.assertIsNone(self.spawner._worker)
        p._handler._confirmed_center = (0, 0)
        p._handler._confirmed_radius = 2
        await self.server.events.emit(PlayerViewEvent(p))
        worker = self.spawner._worker
        self.assertIsNotNone(worker)
        await asyncio.wait_for(worker, 3.)
        self.assertIsNone(self.spawner._worker)
        previous, = self.spawner._owned
        await self.module.remove(previous)
        await asyncio.wait_for(self.spawner._worker, 3.)
        resident, = self.spawner._owned
        self.spawner.max_entities = 2
        # The current resident blocks the next attempt. A rejected attempt
        # leaves the scheduler alive until the last player's departure.
        self.server.events.on(NaturalSpawnEvent, lambda event: setattr(event, 'cancelled', True))
        await self.server.events.emit(PlayerViewEvent(p))
        worker = self.spawner._worker
        self.assertIsNotNone(worker)
        self.world.players.discard(p)
        await self.server.events.emit(PlayerLeaveEvent(p))
        await asyncio.wait_for(worker, 1.)
        self.assertEqual(self.spawner._owned, {resident})
        self.assertTrue(resident.alive)
        await self.spawn_handle.aclose()
        self.assertFalse(resident.alive)
        self.assertIsNone(self.spawner._worker)

    async def test_removing_unoccupied_instance_retires_owned_population_and_releases_selection(self):
        p = await self.player()
        sheep = await self.spawner.try_spawn(p, (30, 64, 0))
        self.assertIsNotNone(sheep)
        self.world.players.remove(p)
        self.server.remove_instance(self.world)
        self.assertFalse(sheep.alive or self.spawner._owned or self.spawner._selected)
        self.assertFalse(self.module.entities)
        await self.spawn_handle.aclose()
        self.assertFalse(hasattr(self.server, '_instance_removal_observers'))


class PassiveSpawningTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = products.ProductTCPTests.asyncTearDown
    player = products.ProductTCPTests.player
    client = products.ProductTCPTests.client
    flags = products.ProductTCPTests.flags
    equip_item = products.ProductTCPTests.equip_item
    click = products.ProductTCPTests.click

    async def asyncSetUp(self):
        await products.ProductTCPTests.asyncSetUp(self)
        self.world.generator.radius = 64
        self.world.generator.state = interaction_data().by_name['grass_block'].default
        self.light = LightingModule(self.world)
        self.server.install(self.light)
        self.motion = LivingPhysicsModule(self.entities, auto_tick=False)
        self.server.install(self.motion)
        self.grazing = SheepGrazingModule(self.products, self.age, auto_tick=False)
        self.server.install(self.grazing)

        def activate(entity):
            self.motion.track(entity)
            self.grazing.track(entity)

        self.spawner = PassiveSpawningModule(self.entities, self.light, self.world, products=self.products,
                                             activate=activate, auto_tick=False, groups=1, random_source=Draws([0, 99, 499]))
        self.spawn_handle = self.server.install(self.spawner)

    async def test_first_and_late_viewers_see_native_color_and_player_can_shear(self):
        client = await self.client()
        sheep = await self.spawner.try_spawn(self.player(client), (30, 64, 0))
        await client.barrier()
        self.assertTrue(self.motion.tracked(sheep))
        self.assertIn(sheep, self.grazing._records)
        self.assertEqual(self.products.color(sheep), 'pink')
        first_spawn = [fixtures.parse_spawn(body) for name, body in client.packets
                       if name == 'spawn_entity' and PacketReader(body).read_varint() == sheep.entity_id]
        self.assertEqual([(row['position'], row['type']) for row in first_spawn],
                         [((30.5, 64., .5), living_entity_types()['sheep'].id)])
        color = self.products.wool_state(sheep)
        self.assertEqual(self.flags(client, sheep), [color])
        other = await self.client('Observer')
        self.assertEqual(self.flags(other, sheep), [color])
        await self.entities.move(sheep, (2.5, 64., .5))
        await self.equip_item(client, 'shears')
        await self.click(client, sheep.entity_id)
        self.assertTrue(self.products.is_sheared(sheep))
        self.assertTrue(any(item.stack == self.inventory.item('pink_wool') for item in self.items.items))
        await self.spawn_handle.aclose()
        await client.barrier()
        removed = []
        for name, body in client.packets:
            if name == 'entity_destroy':
                reader = PacketReader(body)
                removed.extend(reader.read_varint() for _ in range(reader.read_varint()))
        self.assertIn(sheep.entity_id, removed)
        self.assertFalse(self.motion.tracked(sheep))
        self.assertNotIn(sheep, self.grazing._records)

    async def test_capacity_failure_leaves_no_actor_color_or_spawn_packet(self):
        client = await self.client()
        start = len(client.packets)

        def fail(entity):
            self.motion.track(entity)
            raise MemoryError('activation budget')

        self.spawner.activate = fail
        self.assertIsNone(await self.spawner.try_spawn(self.player(client), (30, 64, 0)))
        await client.barrier()
        self.assertFalse(self.spawner._owned or self.spawner._reserved or self.motion._bodies or self.products._states)
        self.assertFalse(any(name == 'spawn_entity' for name, _ in client.packets[start:]))
