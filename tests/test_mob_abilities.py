"""Regression coverage for sleeping mob AI and transactional piglin bartering."""
import asyncio
import unittest
from unittest.mock import patch

from test_content_foundations import _make_player
from test_survival import Clock

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.events import PlayerEntityInteractEvent, PlayerLeaveEvent, PlayerPositionEvent
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.mob_abilities import _BARTER_TABLE, MobAbilitiesModule
from mcserver.modules.mob_registry import MobRegistryModule
from mcserver.modules.player_inventory import PlayerInventoryModule


class AbilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance('lobby', PlatformGenerator(radius=16), game_mode=0)
        self.clock = Clock()
        self.entities = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.inventory = PlayerInventoryModule()
        self.items = ItemEntitiesModule(self.inventory, physics=False, auto_tick=False, clock=self.clock)
        self.server.install(self.entities)
        self.server.install(self.inventory).provide('inventory', self.inventory)
        self.server.install(self.items)
        self.abilities = MobAbilitiesModule(self.entities, items=self.items, auto_tick=False, clock=self.clock)
        self.handle = self.server.install(self.abilities)

    def mob(self, species='piglin', x=2.5, **kwargs):
        ent = self.entities.create(self.world, species, (x, 64., .5), **kwargs)
        self.abilities.on_spawn(ent)
        return ent

    async def test_ground_trade_respects_pickup_delay_and_takes_one_from_stack(self):
        await _make_player(self.server, self.world, 'Trader')
        piglin = self.mob()
        gold = self.inventory.item('gold_ingot', 3)
        dropped = await self.items.spawn(self.world, gold, (5.5, 64., .5))
        await self.abilities.step()
        self.assertEqual(dropped.stack, gold)
        self.clock.advance(1)
        dropped.picking = True
        await self.abilities.step()
        self.assertEqual(dropped.stack, gold)
        dropped.picking = False
        await self.abilities.step()
        await self.abilities.step()
        self.assertEqual(dropped.stack, gold.with_count(2))
        self.assertEqual(self.abilities.equipment_of(piglin)[1], gold.with_count(1))

    async def test_trade_cannot_duplicate_or_lose_reward_when_pool_is_full(self):
        player = await _make_player(self.server, self.world, 'Trader')
        piglin = self.mob()
        gold = self.inventory.item('gold_ingot', 2)
        await self.inventory.set_item(player, 45, gold)
        event = PlayerEntityInteractEvent(player, piglin, 1, (0., 0., 0.), False, gold)
        await self.server.events.emit(event)
        self.assertTrue(event.handled)
        self.assertEqual(self.inventory.inventories[player].slots[45], gold.with_count(1))
        self.items.max_items = 1
        reward = self.inventory.item('dried_ghast')
        self.clock.advance(6)
        with patch.object(self.abilities, '_roll_barter_item', return_value=reward) as roll:
            with self.items.reserve(self.world, ((gold, piglin.position, (0., 0., 0.)),)):
                await self.abilities.step()
                roll.assert_not_called()
                self.assertEqual(self.abilities.equipment_of(piglin)[1], gold.with_count(1))
            self.clock.advance(1)
            await self.abilities.step()
            await self.abilities.step()
            roll.assert_called_once()
        self.assertEqual([i.stack for i in self.items.items], [reward])
        self.assertIsNone(self.abilities.equipment_of(piglin)[1])
        self.assertEqual(self.items.reserved_count, 0)

    async def test_stale_hand_and_baby_do_not_charge_player(self):
        player = await _make_player(self.server, self.world, 'Trader')
        gold = self.inventory.item('gold_ingot')
        stone = self.inventory.item('stone')
        for piglin, held in ((self.mob(), stone), (self.mob(baby=True), gold)):
            await self.inventory.set_item(player, 36, held)
            event = PlayerEntityInteractEvent(player, piglin, 0, (0., 0., 0.), False, gold)
            await self.server.events.emit(event)
            self.assertFalse(event.handled)
            self.assertEqual(self.inventory.inventories[player].held, held)
            self.assertIsNone(self.abilities.equipment_of(piglin)[1])

    async def test_idle_worker_wakes_on_approach_and_sleeps_on_departure(self):
        self.abilities.auto_tick = True
        self.mob('spider')
        self.assertIsNone(self.abilities._worker)
        p = await _make_player(self.server, self.world, 'Steve', pos=(100., 64., .5))
        self.assertIsNone(self.abilities._worker)
        p.connection.play.x = 1.
        await self.server.events.emit(PlayerPositionEvent(p))
        worker = self.abilities._worker
        self.assertIsNotNone(worker)
        self.world.players.remove(p)
        await self.server.events.emit(PlayerLeaveEvent(p))
        await asyncio.wait_for(worker, 1)
        self.assertIsNone(self.abilities._worker)
        self.assertIsNone(self.abilities._timer)
        self.assertIsNone(self.abilities.worker_error)

    async def test_trade_survives_departure_without_idle_polling(self):
        self.abilities.auto_tick = True
        p = await _make_player(self.server, self.world, 'Trader')
        piglin = self.mob()
        gold = self.inventory.item('gold_ingot')
        await self.inventory.set_item(p, 36, gold)
        await self.server.events.emit(PlayerEntityInteractEvent(p, piglin, 0, (0., 0., 0.), False, gold))
        self.world.players.remove(p)
        await self.server.events.emit(PlayerLeaveEvent(p))
        await asyncio.wait_for(self.abilities._worker, 1)
        self.assertIsNone(self.abilities._worker)
        alarm = self.abilities._timer
        self.assertIsNotNone(alarm)
        self.clock.advance(6)
        self.abilities.resume()
        self.assertTrue(alarm.cancelled())
        await asyncio.wait_for(self.abilities._worker, 1)
        self.assertEqual(len(self.items.items), 1)
        self.assertIsNone(self.abilities._timer)

    async def test_barter_ranges_and_components(self):
        offset = 0
        for weight, name, minimum, maximum, extra in _BARTER_TABLE:
            with self.subTest(name=name, extra=extra):
                with patch.object(self.abilities.rng, 'randrange', return_value=offset), \
                     patch.object(self.abilities.rng, 'randint', side_effect=lambda low, high: high):
                    stack = self.abilities._roll_barter_item()
                self.assertEqual(stack.item_id, self.inventory.data.item_id(name))
                self.assertEqual(stack.count, maximum)
                self.assertTrue(self.inventory.data.valid_item(stack))
                if extra == 'soul_speed':
                    self.assertTrue(stack.stored_enchantments or stack.enchantments)
                elif extra:
                    self.assertTrue(stack.is_potion(extra))
            offset += weight
        self.assertEqual(offset, 469)

    async def test_registry_wakes_if_second_player_arrives_immediately(self):
        registry = MobRegistryModule(self.entities)
        self.server.install(registry)
        self.assertTrue(registry.track(self.mob('spider')))
        await _make_player(self.server, self.world, 'Far', pos=(160., 64., .5))
        self.assertIsNone(registry._worker)
        await _make_player(self.server, self.world, 'Near')
        self.assertIsNotNone(registry._worker)
