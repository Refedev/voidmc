import asyncio
import json
from pathlib import Path
import random
import unittest

from mcserver import (CommandEvent, FluidFlowEvent, GameRulesChangedEvent, PlatformGenerator, PlayerDamageEvent,
                      PlayerJoinEvent, PlayerLoginEvent, Server, ServerConfig)
from mcserver.connection import Connection
from mcserver.gamerules import GameRule, game_rule_data
from mcserver.handlers.login import offline_uuid
from mcserver.modules.animal_loot import AnimalLootModule
from mcserver.modules.death import PlayerDeathModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.modules.passive_spawning import PassiveSpawningModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.sleep import SleepModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, ProtocolError
from mcserver.protocol.packets.gamerules import GameRuleValues, SetGameRule
from mcserver.protocol.packets.vitals import ClientCommand, EntityStatus
from mcserver.protocol.state import State
from mcserver.world.clock import WorldClock
from test_framework import Writer
from test_vitals import Clock
from test_visibility import RecordingClient
import test_spawning


NATIVE = json.loads((Path(__file__).parent / 'data/gamerules_native.json').read_bytes())


def encode(packet):
    writer = PacketWriter()
    packet.write(writer)
    return writer.getvalue()


def rows(payload):
    reader = PacketReader(payload)
    result = SetGameRule.read(reader).rows
    assert not reader.remaining()
    return dict(result)


class GameRuleWireTests(unittest.TestCase):
    def test_native_packets_and_exact_typed_parsing(self):
        self.assertEqual((GameRuleValues.ID, SetGameRule.ID, ClientCommand.ID, EntityStatus.ID),
                         tuple(NATIVE['packets'].values()))
        self.assertEqual(ClientCommand.read(PacketReader(bytes.fromhex(NATIVE['request_hex']))).action, 2)
        sample = (('minecraft:keep_inventory', 'true'), ('minecraft:random_tick_speed', '16'))
        self.assertEqual(encode(GameRuleValues(sample)).hex(), NATIVE['values_hex'])
        self.assertEqual(encode(SetGameRule(sample)).hex(), NATIVE['update_hex'])
        self.assertEqual(SetGameRule.read(PacketReader(bytes.fromhex(NATIVE['update_hex']))).rows, sample)
        data = game_rule_data()
        catalog = {name: (value, limits, enabled) for name, value, limits, enabled in data['rules']}
        self.assertEqual(len(catalog), 59)
        self.assertEqual(sum(usable for _, _, usable in catalog.values()), 58)
        for name, fixture in (('keep_inventory', 'bool_parse'), ('random_tick_speed', 'int_parse'),
                              ('fire_spread_radius_around_player', 'signed_parse')):
            rule = GameRule(name, *catalog[name])
            for text, parsed in NATIVE[fixture]:
                with self.subTest(rule=name, text=text):
                    if parsed is None:
                        with self.assertRaises(ValueError):
                            rule.parse(text)
                    else:
                        self.assertEqual(rule.parse(text), parsed)

    def test_packet_bounds_and_unavailable_native_rules(self):
        for count in (-1, 65):
            with self.assertRaises(ProtocolError):
                SetGameRule.read(PacketReader(PacketWriter().write_varint(count).getvalue()))
        invalid = PacketWriter().write_varint(1).write_string('bad^rule').write_string('true')
        with self.assertRaises(ProtocolError):
            SetGameRule.read(PacketReader(invalid.getvalue()))
        with self.assertRaises(ValueError):
            encode(GameRuleValues((('minecraft:keep_inventory', 'x' * 33),)))
        with self.assertRaises(ValueError):
            GameRulesModule(extra_rules=('max_minecart_speed',))


class GameRuleRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('rules', PlatformGenerator(radius=16), game_mode=0)
        self.other = self.server.create_instance('other', PlatformGenerator(radius=16), game_mode=0)
        self.connections = []
        self.clock = Clock()

    async def asyncTearDown(self):
        for connection in self.connections:
            await connection.play.on_close()
            await connection.close()
        await self.server.shutdown()

    async def player(self, name, world=None):
        world = self.world if world is None else world
        connection = Connection(self.server, asyncio.StreamReader(), Writer())
        connection.set_state(State.PLAY)
        connection.username, connection.uuid = name, offline_uuid(name)
        connection.entity_id = self.server.next_entity_id()
        play = connection.play
        play.instance, play.joined = world, True
        play.x, play.y, play.z, play.on_ground = .5, 64., .5, True
        play.player.game_mode = 0
        play.tracker.update(0, 0, 2)
        play._confirmed_center, play._confirmed_radius = (0, 0), 2
        world.players.add(play.player)
        self.connections.append(connection)
        await self.server.events.emit(PlayerJoinEvent(play.player))
        return play.player

    async def test_atomic_typed_changes_sparse_budget_and_removal(self):
        before_tasks = asyncio.all_tasks()
        rules = GameRulesModule(extra_rules=('random_tick_speed',), max_instances=1)
        handle = self.server.install(rules)
        changes = []
        self.server.events.on(GameRulesChangedEvent, lambda event: changes.append(event))
        with self.assertRaises(ValueError):
            await rules.update(self.world, {'pvp': False, 'players_sleeping_percentage': False})
        self.assertTrue(rules.get(self.world, 'pvp'))
        self.assertFalse(changes or rules._worlds)
        self.assertTrue(await rules.update(self.world, {'pvp': False, 'minecraft:random_tick_speed': 16}))
        self.assertEqual(changes[-1].names, ('pvp', 'random_tick_speed'))
        self.assertEqual((rules.get(self.world, 'pvp'), rules.get(self.world, 'random_tick_speed')), (False, 16))
        self.assertTrue(rules.get(self.other, 'pvp'))
        with self.assertRaises(MemoryError):
            await rules.set(self.other, 'pvp', False)
        await rules.update(self.world, {'pvp': True, 'random_tick_speed': 3})
        self.assertFalse(rules._worlds)
        self.assertTrue(await rules.set(self.other, 'pvp', False))
        self.server.remove_instance(self.other)
        self.assertFalse(rules._worlds)
        await handle.aclose()
        self.assertFalse(hasattr(self.server, '_game_rules'))
        self.assertEqual(asyncio.all_tasks(), before_tasks)

    async def test_advance_time_freezes_and_restores_fraction_and_custom_rate(self):
        rules = GameRulesModule()
        self.server.install(rules)
        self.world._time = WorldClock(18000, 1.25, source=self.clock)
        self.clock.advance(.14)
        ticks, remainder, rate = self.world.time_snapshot()
        self.assertEqual((ticks, rate), (18003, 1.25))
        self.assertAlmostEqual(remainder, .5)
        self.assertTrue(await rules.set(self.world, 'advance_time', False))
        self.clock.advance(400.)
        self.assertEqual(self.world.time_snapshot(), (ticks, remainder, 0.))
        self.assertFalse(rules.get(self.world, 'advance_time'))
        self.assertTrue(await rules.set(self.world, 'advance_time', True))
        self.clock.advance(.1)
        self.assertEqual(self.world.time_snapshot()[0], 18006)
        self.assertEqual(self.world.time_rate, 1.25)
        self.assertEqual(self.other.time_rate, 0.)
        self.assertFalse(rules._worlds or rules._rates)

    async def test_player_damage_guards_use_native_tags_and_live_rule_changes(self):
        vital = VitalsModule(clock=self.clock)
        self.server.install(vital)
        rules = GameRulesModule()
        self.server.install(rules)
        victim, attacker = await self.player('Victim'), await self.player('Attacker')
        await rules.update(self.world, {'fall_damage': False, 'fire_damage': False, 'drowning_damage': False,
                                        'freeze_damage': False, 'pvp': False})
        for kind in ('fall', 'ender_pearl', 'stalagmite', 'lava', 'on_fire', 'drown', 'freeze'):
            self.assertFalse(await vital.damage(victim, 3., damage_type='minecraft:' + kind), kind)
        self.assertFalse(await vital.damage(victim, 4., damage_type='minecraft:player_attack', attacker=attacker))
        self.assertEqual(vital.get(victim).health, 20.)
        await rules.set(self.world, 'fall_damage', True)

        async def disable_during_attempt(event):
            await rules.set(self.world, 'fall_damage', False)
        unsubscribe = self.server.events.on(PlayerDamageEvent, disable_during_attempt)
        self.assertFalse(await vital.damage(victim, 3., damage_type='minecraft:fall'))
        unsubscribe()
        await rules.set(self.world, 'pvp', True)
        self.assertTrue(await vital.damage(victim, 4., damage_type='minecraft:player_attack', attacker=attacker))
        self.assertEqual(vital.get(victim).health, 16.)

    async def test_keep_inventory_and_mob_drops_change_real_item_and_xp_commits(self):
        vital = VitalsModule(clock=self.clock)
        inventory = PlayerInventoryModule()
        entities = LivingEntitiesModule(clock=self.clock)
        for provider in (vital, inventory, entities):
            self.server.install(provider)
        items = ItemEntitiesModule(inventory, auto_tick=False, physics=False, clock=self.clock)
        xp = ExperienceModule(vital, auto_tick=False, physics=False, clock=self.clock)
        self.server.install(items)
        self.server.install(xp)
        self.server.install(PlayerDeathModule(vital, items, experience=xp, auto_tick=False))
        self.server.install(AnimalLootModule(entities, items=items, experience=xp, auto_tick=False, rng=random.Random(4)))
        rules = GameRulesModule()
        self.server.install(rules)
        keeper, hunter = await self.player('Keeper'), await self.player('Hunter')
        dropper = await self.player('Dropper', self.other)
        for player in (keeper, dropper):
            await inventory.set_item(player, 36, inventory.item('apple', 3))
            await vital.set_experience(player, .25, 5, 66)
        await rules.update(self.world, {'keep_inventory': True, 'mob_drops': False})
        self.assertTrue(await vital.damage(keeper, 1000., bypass_immunity=True))
        self.assertEqual(inventory.inventories[keeper].held.count, 3)
        self.assertEqual(vital.get(keeper).experience, 66)
        self.assertFalse(items.items or xp.orbs)
        self.assertTrue(await vital.damage(dropper, 1000., bypass_immunity=True))
        self.assertIsNone(inventory.inventories[dropper].held)
        self.assertEqual(vital.get(dropper).experience, 0)
        self.assertTrue(any(item.instance is self.other for item in items.items))
        self.assertTrue(any(orb.instance is self.other for orb in xp.orbs))

        async def kill():
            cow = await entities.spawn(self.world, 'cow', (2.5, 64., .5), max_health=1.)
            self.assertTrue(await entities.damage(cow, 2., attacker=hunter))
        await kill()
        self.assertFalse(any(drop.instance is self.world for drop in (*items.items, *xp.orbs)))
        await rules.set(self.world, 'mob_drops', True)
        await kill()
        self.assertTrue(any(item.instance is self.world for item in items.items))
        self.assertTrue(any(orb.instance is self.world for orb in xp.orbs))

    async def test_regeneration_and_sleep_threshold_respond_without_global_tick(self):
        vital = VitalsModule(clock=self.clock)
        inventory = PlayerInventoryModule()
        self.server.install(vital)
        self.server.install(inventory)
        nutrition = MetabolismModule(vital, auto_tick=False)
        sleep = SleepModule(inventory, vital, auto_tick=False)
        self.server.install(nutrition)
        self.server.install(sleep)
        rules = GameRulesModule()
        self.server.install(rules)
        actor = await self.player('Actor')
        await self.player('Friend')
        await vital.damage(actor, 5., bypass_immunity=True)
        self.assertIn(actor, nutrition.queue.pending)
        await rules.update(self.world, {'natural_health_regeneration': False, 'players_sleeping_percentage': 50})
        self.assertNotIn(actor, nutrition.queue.pending)
        self.assertEqual(sleep._needed(self.world), 1)
        self.clock.advance(5.)
        await nutrition.queue.step()
        self.assertEqual(vital.get(actor).health, 15.)
        await rules.update(self.world, {'natural_health_regeneration': True, 'players_sleeping_percentage': 100})
        self.assertIn(actor, nutrition.queue.pending)
        self.assertEqual(sleep._needed(self.world), 2)
        self.clock.advance(5.)
        await nutrition.queue.step()
        self.assertGreater(vital.get(actor).health, 15.)

    async def test_water_and_lava_source_conversion_are_per_world(self):
        flow = WaterFlowModule(auto_tick=False, clock=self.clock, lava=True)
        self.server.install(flow)
        rules = GameRulesModule()
        self.server.install(rules)
        for world in (self.world, self.other):
            for liquid, z in (('water', 0), ('lava', 8)):
                block = flow.rules.data.by_name[liquid]
                world.set_blocks((x, 64, z, block.state(level=level), True)
                                 for x, level in ((-1, 0), (0, 1), (1, 0)))
        async def change_during_flow(event):
            await rules.set(event.instance, 'water_source_conversion', False)
        unsubscribe = self.server.events.on(FluidFlowEvent, change_during_flow)
        self.assertFalse(await flow._apply(self.world, (0, 64, 0)))
        unsubscribe()
        self.assertEqual(flow.rules.level(self.world.get_block(0, 64, 0)), 1)
        await rules.update(self.world, {'water_source_conversion': False, 'lava_source_conversion': True})
        for world, levels in ((self.world, (1, 0)), (self.other, (0, 2))):
            await flow._apply(world, (0, 64, 0))
            await flow._apply(world, (0, 64, 8), lava=True)
            self.assertEqual(flow.rules.level(world.get_block(0, 64, 0)), levels[0])
            self.assertEqual(flow.lava_rules.level(world.get_block(0, 64, 8)), levels[1])


class GameRuleSpawnTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_spawning.SpawningTests.asyncSetUp
    asyncTearDown = test_spawning.SpawningTests.asyncTearDown
    player = test_spawning.SpawningTests.player

    async def test_global_and_hostile_spawning_gates_are_distinct(self):
        passive = PassiveSpawningModule(self.module, self.light, self.world, auto_tick=False)
        self.server.install(passive)
        rules = GameRulesModule()
        self.server.install(rules)
        player = await self.player()
        self.assertTrue(passive._player(player))
        await rules.set(self.world, 'spawn_mobs', False)
        self.assertIsNone(await self.spawn.try_spawn(player, (30, 64, 0)))
        self.assertFalse(passive._player(player))
        await rules.update(self.world, {'spawn_mobs': True, 'spawn_monsters': False})
        self.assertTrue(passive._player(player))
        self.assertIsNone(await self.spawn.try_spawn(player, (30, 64, 0)))
        await rules.set(self.world, 'spawn_monsters', True)
        self.assertIsNotNone(await self.spawn.try_spawn(player, (30, 64, 0)))


class GameRuleTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_permission_checked_native_requests_atomic_changes_and_revocation(self):
        server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        world = server.create_instance('rules', PlatformGenerator(radius=16), game_mode=0)
        other = server.create_instance('other', PlatformGenerator(radius=16), game_mode=1)
        server.default_instance = world
        allowed = set()
        rules = GameRulesModule(authorize=lambda player: player in allowed)
        handle = server.install(rules)
        server.events.on(PlayerJoinEvent, lambda event: allowed.add(event.player) if event.player.username == 'Editor' else None)
        def login(event):
            if event.player.username == 'Guest':
                event.instance = other
        server.events.on(PlayerLoginEvent, login)
        server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await server.start()
        self.addAsyncCleanup(server.shutdown)
        port = listener.sockets[0].getsockname()[1]

        async def connect(name):
            client = await RecordingClient.open(port)
            self.addAsyncCleanup(client.close)
            await client.configure(name)
            await client.load()
            await client.barrier()
            return client

        editor, guest = await connect('Editor'), await connect('Guest')
        actor, = world.players
        disabled, enabled = NATIVE['permissions']
        self.assertIn(('entity_status', encode(EntityStatus(actor.entity_id, enabled))), editor.packets)
        request = bytes.fromhex(NATIVE['request_hex'])
        await guest.send(ClientCommand.ID, request)
        await guest.send(SetGameRule.ID, encode(SetGameRule((('minecraft:keep_inventory', 'true'),))))
        await guest.barrier()
        self.assertFalse(rules.get(other, 'keep_inventory'))
        self.assertFalse(any(name == 'game_rule_values' for name, _ in guest.packets))

        await editor.send(ClientCommand.ID, request)
        values = rows(await editor.until('game_rule_values'))
        self.assertEqual(values['minecraft:keep_inventory'], 'false')
        self.assertEqual(len(values), 20)
        self.assertEqual(values['minecraft:locator_bar'], 'true')
        self.assertEqual(values['minecraft:advance_weather'], 'true')
        self.assertEqual(values['minecraft:random_tick_speed'], '3')
        self.assertEqual(values['minecraft:max_snow_accumulation_height'], '1')
        await editor.send(SetGameRule.ID, encode(SetGameRule((('keep_inventory', 'true'), ('pvp', 'broken')))))
        await editor.barrier()
        self.assertFalse(rules.get(world, 'keep_inventory'))
        batch = (('minecraft:keep_inventory', 'true'), ('minecraft:players_sleeping_percentage', '50'))
        await editor.send(SetGameRule.ID, encode(SetGameRule(batch)))
        await editor.barrier()
        self.assertEqual((rules.get(world, 'keep_inventory'), rules.get(world, 'players_sleeping_percentage')), (True, 50))
        self.assertFalse(rules.get(other, 'keep_inventory'))
        start = len(editor.packets)
        allowed.clear()
        await editor.send(ClientCommand.ID, request)
        await editor.barrier()
        self.assertIn(('entity_status', encode(EntityStatus(actor.entity_id, disabled))), editor.packets[start:])
        self.assertFalse(any(name == 'game_rule_values' for name, _ in editor.packets[start:]))
        await handle.aclose()
        self.assertFalse(hasattr(server, '_game_rules'))
