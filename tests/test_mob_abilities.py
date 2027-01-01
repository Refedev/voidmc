"""Regression coverage for sleeping mob AI and transactional piglin bartering."""
import asyncio
import unittest
from unittest.mock import patch

from test_content_foundations import _make_player
from test_survival import Clock

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.events import (BlocksChangedEvent, EntityDamageEvent, PlayerEntityInteractEvent,
                             PlayerLeaveEvent, PlayerPositionEvent)
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.mob_abilities import _BARTER_TABLE, MobAbilitiesModule
from mcserver.modules.mob_registry import MobRegistryModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule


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

    async def test_phantom_sweep_uses_inflated_body_and_only_local_cats(self):
        from mcserver.modules.taming import TamingModule
        vitals = VitalsModule(clock=self.clock, auto_combat=False)
        self.server.install(vitals)
        registry = MobRegistryModule(self.entities, vitals=vitals, auto_tick=False)
        self.server.install(registry)
        taming = TamingModule(self.inventory, self.entities, auto_tick=False)
        self.server.install(taming)
        player = await _make_player(self.server, self.world, 'Sleeper')
        phantom = self.mob('phantom', 1.)
        self.assertTrue(registry.track(phantom))
        brain = registry._brains[phantom]
        cat = self.entities.create(self.world, 'cat', (-15., 64., 16.5))
        other = self.server.create_instance('elsewhere')
        self.entities.create(other, 'cat', phantom.position)
        self.entities.create(self.world, 'ocelot', (.5,64.,.5))
        class LocalOnly(dict):
            def values(self):
                raise AssertionError('global scan')
        original = self.entities._entities
        try:
            self.entities._entities = LocalOnly(original)
            self.assertIsNotNone(taming.repel_vector(phantom))
        finally:
            self.entities._entities = original
        self.assertFalse(await registry.attack(phantom, player, brain))
        self.assertEqual(vitals.get(player).health,20.)
        await self.entities.move(cat, (-18., 64., 16.5))
        self.assertTrue(await registry.attack(phantom, player, brain))

    async def test_full_or_unwritable_hive_keeps_nectar_and_sends_no_update(self):
        await _make_player(self.server, self.world, 'Keeper')
        bee = self.mob('bee')
        state = self.abilities._states[bee]
        state.bee_nectar = True
        hive = interaction_data().by_name['beehive']
        events = []
        self.server.events.on(BlocksChangedEvent, events.append)
        pos = (2, 64, 0)
        with patch.object(self.abilities.rng, 'randint', return_value=0):
            self.world.set_block(*pos, hive.state(honey_level=5))
            await self.abilities.step()
            self.assertTrue(state.bee_nectar)
            self.clock.advance(6)
            self.world.set_block(*pos, hive.state(honey_level=2))
            with patch.object(type(self.world), 'set_block', side_effect=MemoryError):
                await self.abilities.step()
            self.assertTrue(state.bee_nectar)
            self.assertEqual(events, [])
            self.clock.advance(6)
            await self.abilities.step()
        self.assertFalse(state.bee_nectar)
        self.assertEqual(self.world.get_block(*pos), hive.state(honey_level=3))
        self.assertEqual(len(events), 1)

    async def test_full_effect_store_does_not_interrupt_sting_or_next_attack(self):
        vitals = VitalsModule(clock=self.clock, auto_combat=False)
        effects = StatusEffectsModule(vitals, max_effects=1, auto_tick=False)
        self.server.install(vitals)
        self.server.install(effects)
        self.abilities.vitals = vitals
        self.abilities.effects = effects
        player = await _make_player(self.server, self.world, 'Beekeeper')
        await effects.apply(player, 'night_vision', duration=-1)
        bee = self.mob('bee')
        await self.abilities.on_melee_hit(bee, player)
        self.assertTrue(self.abilities._states[bee].bee_stung)
        self.assertEqual(effects.level(player, 'poison'), 0)
        self.assertEqual((effects._prepared, effects._reserved), (0, 0))
        await effects.remove(player)
        await self.abilities.on_melee_hit(self.mob('cave_spider'), player)
        self.assertEqual(effects.level(player, 'poison'), 1)

    async def test_sting_without_effects_can_only_hit_once_and_alerts_local_bees(self):
        vitals = VitalsModule(clock=self.clock, auto_combat=False)
        self.server.install(vitals)
        registry = MobRegistryModule(self.entities, vitals=vitals, auto_tick=False)
        self.server.install(registry)
        player = await _make_player(self.server, self.world, 'Beekeeper')
        bee = self.mob('bee', x=1.5)
        near = self.mob('bee', x=-20.5)
        far = self.mob('bee', x=-20.6)
        other = self.server.create_instance('elsewhere')
        remote = self.entities.create(other, 'bee', bee.position)
        for mob in (bee, near, far, remote):
            self.assertTrue(registry.track(mob))
        self.assertTrue(self.abilities.anger_bee(bee, player))
        self.assertTrue(await registry.attack(bee, player, registry._brains[bee]))
        state = self.abilities._states[bee]
        self.assertTrue(state.bee_stung)
        self.assertIsNone(registry._brains[bee].target)
        self.assertNotIn(bee, registry._targeted)
        self.assertIs(registry._brains[near].provoked_by, player)
        self.assertIsNone(registry._brains[far].provoked_by)
        self.assertIsNone(registry._brains[remote].provoked_by)
        self.clock.advance(3)
        self.assertFalse(self.abilities.anger_bee(bee, player))
        self.assertFalse(registry.provoke(bee, player))
        registry.on_hit(bee, player, 1.)
        self.assertIsNone(registry._brains[bee].provoked_by)
        self.assertFalse(await registry.attack(bee, player, registry._brains[bee]))
        self.clock.advance(60)
        await self.abilities.step()
        self.assertTrue(bee.dead)

    async def test_cancelled_post_sting_damage_does_not_restart_empty_world_worker(self):
        player = await _make_player(self.server, self.world, 'Keeper')
        bee = self.mob('bee')
        damage = []

        def veto(event):
            damage.append(event.entity)
            event.cancelled = True

        self.server.events.on(EntityDamageEvent, veto)
        await self.abilities.on_melee_hit(bee, player)
        self.world.players.remove(player)
        await self.server.events.emit(PlayerLeaveEvent(player))
        self.clock.advance(61)
        self.abilities.auto_tick = True
        self.abilities.resume()
        await asyncio.wait_for(self.abilities._worker, 1)
        self.assertEqual(damage, [bee])
        self.assertFalse(bee.dead)
        self.assertIsNone(self.abilities._timer)
        self.assertIsNone(self.abilities._worker)
        self.assertIsNone(self.abilities.worker_error)

    async def test_enderman_pickup_respects_rules_and_does_not_broadcast_a_replaced_block(self):
        rules = GameRulesModule(defaults={'mob_griefing': False})
        self.server.install(rules)
        await _make_player(self.server, self.world, 'Builder')
        enderman = self.mob('enderman')
        state = self.abilities._states[enderman]
        pos = (2, 64, 0)
        blocks = interaction_data().by_name
        dirt, stone = blocks['dirt'].default, blocks['stone'].default
        self.world.set_block(*pos, dirt)
        events = []

        def replace(event):
            events.append((event.changes, state.carry_state))
            self.world.set_block(*pos, stone)

        self.server.events.on(BlocksChangedEvent, replace)
        with patch.object(self.abilities.rng, 'random', return_value=0), \
             patch.object(self.abilities.rng, 'randint', return_value=0), \
             patch('mcserver.modules.block_interaction.broadcast_changes') as broadcast:
            await self.abilities.step()
            self.assertEqual(self.world.get_block(*pos), dirt)
            self.assertIsNone(state.carry_state)
            self.assertFalse(events)
            await rules.set(self.world, 'mob_griefing', True)
            self.clock.advance(8)
            await self.abilities.step()
            broadcast.assert_not_awaited()
        self.assertEqual(events, [(((pos, dirt, 0),), dirt)])
        self.assertEqual(self.world.get_block(*pos), stone)

    async def test_enderman_near_vertical_limits_skips_outside_pickup(self):
        for y, delta in ((-64, -1), (319, 1)):
            pos = (2.5, float(y), .5)
            await _make_player(self.server, self.world, 'Edge' + str(y + 64), pos=pos)
            ent = self.entities.create(self.world, 'enderman', pos)
            self.abilities.on_spawn(ent)
            with patch.object(self.abilities.rng, 'random', return_value=0), \
                 patch.object(self.abilities.rng, 'randint', side_effect=(0, delta, 0)):
                await self.abilities.step()
            self.assertIsNone(self.abilities._states[ent].carry_state)

    async def test_breeze_updates_both_door_halves_and_preserves_water(self):
        blocks = interaction_data().by_name
        door, hatch = blocks['oak_door'], blocks['oak_trapdoor']
        lower, upper, wet = (0, 66, 0), (0, 67, 0), (1, 64, 0)
        self.world.set_block(*lower, door.state(half="lower", open=False))
        self.world.set_block(*upper, door.state(half="upper", open=False))
        self.world.set_block(*wet, hatch.state(open=False, waterlogged=True), fluid=True)
        events = []
        self.server.events.on(BlocksChangedEvent, events.append)
        await self.abilities._toggle_breeze_blocks(self.world, (.5, 64., .5))
        self.assertEqual(len(events), 1)
        self.assertCountEqual([p for p, _, _ in events[0].changes], (lower, upper, wet))
        for pos in (lower, upper, wet):
            self.assertTrue(interaction_data().properties(self.world.get_block(*pos))['open'])
        chunk = self.world._read_blocks(0, 0)
        section, index = chunk._position(*wet)
        self.assertEqual(chunk._sections[section].value(index) & 1, 1)

    async def test_breeze_publishes_only_the_committed_batch(self):
        lever = interaction_data().by_name['lever'].state(powered=False)
        positions = [(x, 64+y, z) for y in range(-2, 3) for z in range(-3, 4)
                     for x in range(-3, 4) if x*x + y*y + z*z <= 9]
        for pos in positions:
            self.world.set_block(*pos, lever)
        with patch('mcserver.modules.block_interaction.broadcast_changes') as broadcast:
            await self.abilities._toggle_breeze_blocks(self.world, (.5, 64., .5))
            broadcast.assert_awaited_once()
            changed = {p: self.world.get_block(*p) for p in positions if self.world.get_block(*p) != lever}
            self.assertEqual(len(changed), 64)
            self.assertEqual(broadcast.await_args.args[1], changed)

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
