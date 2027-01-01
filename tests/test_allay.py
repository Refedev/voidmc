import asyncio
import math
import unittest
from unittest.mock import patch

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.events import PlayerEntityInteractEvent, PlayerLeaveEvent, PlayerViewEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.taming import TamingModule
from mcserver.world.item_physics import ItemPhysics
from mcserver.world.navigation import flight_clear
from test_content_foundations import _make_player
from test_survival import Clock


class AllayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance('lake', PlatformGenerator(radius=16), game_mode=0)
        self.clock = Clock()
        self.entities = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.inventory = PlayerInventoryModule()
        self.items = ItemEntitiesModule(self.inventory, physics=False, auto_tick=False, clock=self.clock)
        self.pets = TamingModule(self.inventory, self.entities, items=self.items, auto_tick=False, clock=self.clock)
        for module in (self.entities, self.inventory, self.items, self.pets):
            self.server.install(module)
        self.player = await _make_player(self.server, self.world, 'Gatherer')
        self.inv = self.inventory.inventories[self.player]
        self.allay = self.entities.create(self.world, 'allay', (4., 64., .5))

    async def interact(self, item):
        self.inv.slots[45] = item
        event = PlayerEntityInteractEvent(self.player, self.allay, 1, (0., .3, 0.), False, item)
        await self.server.events.emit(event)
        return event.handled

    async def finish_flight(self, drop):
        for _ in range(60):
            if drop.alive:
                return
            before = self.allay.position
            self.clock.advance(.1)
            await self.pets.step()
            self.assertLessEqual(math.dist(before, self.allay.position), .400001)
        self.fail('Allay did not finish its delivery')

    async def test_empty_world_stops_worker_and_view_wakes_it(self):
        self.pets.auto_tick = True
        await self.interact(self.inventory.item('apple'))
        first = self.pets._worker
        self.assertIsNotNone(first)
        self.world.players.remove(self.player)
        await asyncio.wait_for(asyncio.shield(first), 1.)
        self.assertIsNone(self.pets._worker)
        self.world.players.add(self.player)
        await self.server.events.emit(PlayerViewEvent(self.player))
        second = self.pets._worker
        self.assertIsNotNone(second)
        self.assertIsNot(first, second)
        await self.interact(None)
        await asyncio.wait_for(asyncio.shield(second), 1.)
        self.assertIsNone(self.pets._worker)

    async def test_sample_returns_directly_at_capacity_and_releases_owner(self):
        self.assertFalse(await self.interact(None))
        self.assertFalse(self.pets._needs_worker())
        sample = self.inventory.item('diamond', 2)
        self.assertTrue(await self.interact(sample))
        self.assertEqual(self.inv.slots[45], sample.with_count(1))
        self.items.max_items = 0
        self.assertTrue(await self.interact(None))
        self.assertEqual(self.inv.slots[45], sample.with_count(1))
        self.assertFalse(self.pets._owners or self.pets._pets or self.pets._needs_worker())

    async def test_delivery_preserves_identity_lifetime_and_respects_pickup(self):
        sample = self.inventory.item('potion').with_potion('healing')
        await self.interact(sample)
        wrong = await self.items.spawn(self.world, sample.with_potion('water'), self.allay.position)
        drop = await self.items.spawn(self.world, sample, (4., 65., .5))
        expires = drop.expires_at
        self.items.max_items = 2
        await self.pets.step()
        self.assertEqual(drop.position, (4., 65., .5))
        self.clock.advance(.6)
        drop.picking = True
        await self.pets.step()
        self.assertEqual(drop.position, (4., 65., .5))
        drop.picking = False
        self.clock.advance(.6)
        await self.pets.step()
        self.assertFalse(drop.alive)
        self.assertIsNone(drop.key)
        self.assertEqual(self.items.reserved_count, 1)
        with self.assertRaises(MemoryError):
            await self.items.spawn(self.world, sample, self.allay.position)
        self.assertIsNone(self.items._carry(drop, self.allay.entity_id))
        self.assertEqual(wrong.position, self.allay.position)
        await self.finish_flight(drop)
        self.assertEqual(self.items.reserved_count, 0)
        self.assertEqual(drop.position, self.player.position)
        self.assertLessEqual(math.dist(self.allay.position, self.player.position), 1.5)
        self.assertEqual(drop.expires_at, expires)
        revision = self.items._scene_version
        self.clock.advance(1.)
        await self.pets.step()
        self.assertEqual(self.items._scene_version, revision)
        self.assertIn(drop, self.items.items)

    async def test_note_block_priority_expiry_and_vertical_flight(self):
        sample = self.inventory.item('apple')
        await self.interact(sample)
        a, b = (-3, 63, 0), (2, 63, 0)
        for pos in (a, b):
            self.world.set_block(*pos, interaction_data().by_name['note_block'].default)
            await self.pets.on_note_block_played(self.world, pos)
        self.assertEqual(self.pets.pet_state(self.allay).note_block_pos, a)
        drop = await self.items.spawn(self.world, sample, (4., 67., .5), pickup_delay=0.)
        before = self.allay.position
        await self.pets.step()
        self.assertAlmostEqual(math.dist(before, self.allay.position), .4)
        for _ in range(8):
            self.clock.advance(.1)
            await self.pets.step()
        self.assertFalse(drop.alive)
        await self.finish_flight(drop)
        self.assertEqual(drop.position, (-2.5, 64., .5))
        self.clock.advance(31.)
        await self.items.teleport(drop, self.allay.position)
        await self.pets.step()
        await self.finish_flight(drop)
        self.assertEqual(drop.position, self.player.position)

    async def start_delivery(self, lifetime=300.):
        sample = self.inventory.item('apple')
        await self.interact(sample)
        drop = await self.items.spawn(self.world, sample, self.allay.position,
                                      pickup_delay=0., lifetime=lifetime)
        await self.pets.step()
        await self.pets.step()
        self.assertFalse(drop.alive)
        self.assertEqual(self.items.reserved_count, 1)
        return drop

    async def test_return_flight_clears_a_wall_with_body_and_keeps_payload(self):
        drop = await self.start_delivery()
        stone = interaction_data().by_name['stone'].default
        for z in range(-3, 4):
            self.world.set_block(2, 64, z, stone)
        solver = ItemPhysics(self.allay.width, self.allay.height)
        r = self.allay.width * .5
        peak = 64.
        for _ in range(40):
            if drop.alive:
                break
            previous = self.allay.position
            self.clock.advance(.1)
            await self.pets.step()
            x, y, z = self.allay.position
            peak = max(peak, y)
            self.assertLessEqual(math.dist(previous, (x, y, z)), .400001)
            self.assertTrue(solver.clear(self.world, (x-r,y,z-r,x+r,y+self.allay.height,z+r), {}))
        self.assertGreaterEqual(peak, 65.)
        self.assertTrue(drop.alive)
        self.assertEqual(drop.position, self.player.position)
        self.assertEqual(self.items.reserved_count, 0)

    async def test_thin_pane_blocks_pickup_and_fence_extends_above_block(self):
        blocks = interaction_data().by_name
        self.world.set_block(3, 64, 0, blocks['glass_pane'].default)
        sample = self.inventory.item('apple')
        await self.interact(sample)
        drop = await self.items.spawn(self.world, sample, (3.1, 64., .5), pickup_delay=0.)
        self.assertFalse(flight_clear(self.allay, drop.position))
        await self.pets.step()
        self.assertTrue(drop.alive)
        self.assertEqual(self.items.reserved_count, 0)
        self.world.set_block(3, 64, 0, 0)
        self.world.set_block(3, 63, 0, blocks['oak_fence'].default)
        self.assertFalse(flight_clear(self.allay, drop.position))

    async def test_sealed_path_releases_cargo_on_near_side(self):
        drop = await self.start_delivery()
        stone = interaction_data().by_name['stone'].default
        for z in range(-3, 4):
            for y in range(64, 68):
                self.world.set_block(2, y, z, stone)
        for _ in range(12):
            self.clock.advance(.55)
            await self.pets.step()
            if drop.alive:
                break
        self.assertTrue(drop.alive)
        self.assertGreater(drop.x, 3.)
        self.assertEqual(self.items.reserved_count, 0)
        self.clock.advance(1.)
        await self.pets.step()
        self.assertTrue(drop.alive)
        for y in range(64, 68):
            self.world.set_block(2, y, 0, 0)
        self.clock.advance(5.)
        await self.pets.step()
        self.assertFalse(drop.alive)
        await self.finish_flight(drop)
        self.assertEqual(drop.position, self.player.position)

    async def test_low_ceiling_forces_side_detour(self):
        drop = await self.start_delivery()
        stone = interaction_data().by_name['stone'].default
        self.world.set_block(2, 64, 0, stone)
        for x in range(5):
            for z in range(-2, 3):
                self.world.set_block(x, 65, z, stone)
        furthest = 0.
        for _ in range(35):
            self.clock.advance(.1)
            await self.pets.step()
            x, y, z = self.allay.position
            self.assertLessEqual(y+self.allay.height, 65.)
            furthest = max(furthest, abs(z-.5))
            if drop.alive:
                break
        self.assertGreaterEqual(furthest, .9)
        self.assertEqual(drop.position, self.player.position)

    async def test_shared_detour_budget_defers_excess_searches(self):
        sample = self.inventory.item('apple')
        self.world.set_block(2, 64, 0, interaction_data().by_name['glass_pane'].default)
        for _ in range(5):
            ent = self.entities.create(self.world, 'allay', (2.8, 64., .5))
            self.pets._register_pet(ent, self.player, 'allay').held_item = sample
        drop = await self.items.spawn(self.world, sample, (2.1, 64., .5), pickup_delay=0.)
        with patch('mcserver.modules.taming.flight_detour', return_value=()) as search:
            for expected in (2, 4, 5):
                await self.pets.step()
                self.assertEqual(search.call_count, expected)
        self.assertTrue(drop.alive)

    async def test_owner_leaving_and_carrier_removal_release_once(self):
        drop = await self.start_delivery()
        self.pets._on_owner_leave(PlayerLeaveEvent(self.player))
        self.assertEqual(drop.position, self.allay.position)
        await self.entities.remove(self.allay)
        self.assertEqual(self.items.items, (drop,))
        self.assertEqual(self.items.reserved_count, 0)

    async def test_sample_return_releases_carried_stack_separately(self):
        drop = await self.start_delivery()
        self.assertTrue(await self.interact(None))
        self.assertEqual(self.inv.slots[45], drop.stack)
        self.assertEqual(self.items.items, (drop,))
        self.assertEqual(drop.position, self.allay.position)
        self.assertEqual(self.items.reserved_count, 0)

    async def test_expired_cargo_does_not_respawn(self):
        await self.start_delivery(lifetime=.1)
        self.clock.advance(.2)
        await self.pets.step()
        self.assertFalse(self.items.items or self.items.reserved_count)
        self.assertIsNone(self.pets.pet_state(self.allay).cargo)

    async def test_removing_carrier_or_module_releases_original_slot(self):
        drop = await self.start_delivery()
        await self.entities.remove(self.allay)
        self.assertEqual(self.items.items, (drop,))
        self.assertEqual(self.items.reserved_count, 0)
        self.allay = self.entities.create(self.world, 'allay', drop.position)
        await self.interact(drop.stack)
        await self.pets.step()
        self.assertEqual(self.items.reserved_count, 1)
        await self.pets._context.aclose()
        self.assertEqual(self.items.items, (drop,))
        self.assertEqual(self.items.reserved_count, 0)

    async def test_search_ignores_distant_and_expired_drops(self):
        sample = self.inventory.item('apple')
        for i in range(730):
            with self.items.reserve(self.world, ((sample, (100.+4*i, 64., .5), (0., 0., 0.)),),
                                    pickup_delay=0.) as batch:
                batch.commit()
        await self.items.spawn(self.world, sample, (4., 64., .5), pickup_delay=0., lifetime=1.)
        self.clock.advance(2.)
        near = await self.items.spawn(self.world, sample, (-12., 64., .5), pickup_delay=0.)
        class LocalOnly(dict):
            def __getitem__(self, key):
                if key != near.entity_id and key < near.entity_id - 1:
                    raise AssertionError('distant item read')
                return super().__getitem__(key)
        original = self.items._items
        try:
            self.items._items = LocalOnly(original)
            self.assertEqual(list(self.items._local_drops(self.world, self.allay.position, 16.)), [(near, 16.)])
        finally:
            self.items._items = original
