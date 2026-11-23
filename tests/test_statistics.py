import asyncio
import json
from pathlib import Path
import unittest

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.events import (
    BlockPlaceEvent, CommandEvent, CraftEvent, ItemDropEvent, ItemPickupEvent,
    PacketReceiveEvent, PlayerDeathEvent, PlayerJoinEvent, PlayerLeaveEvent, PlayerRespawnedEvent,
)
from mcserver.handlers.login import offline_uuid
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.statistics import StatisticsModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ContainerClick, PlayerDigging, UseItemOn
from mcserver.protocol.packets.statistics import Statistics
from mcserver.protocol.packets.vitals import ClientCommand
from mcserver.protocol.state import State
from mcserver.statistics import MAX_STATISTIC, note_sleep, statistics_data
from test_framework import Writer
from test_survival import Clock
from test_visibility import RecordingClient


NATIVE = json.loads((Path(__file__).parent / 'data/statistics_native.json').read_bytes())
REQUEST = bytes.fromhex(NATIVE['request_hex'])


def body(packet):
    writer = PacketWriter()
    packet.write(writer)
    return writer.getvalue()


def rows(payload):
    reader = PacketReader(payload)
    result = [tuple(reader.read_varint() for _ in range(3)) for _ in range(reader.read_varint())]
    assert not reader.remaining()
    return result


class StatisticsProtocolTests(unittest.TestCase):
    def test_native_request_response_and_registry_bounds(self):
        self.assertEqual((Statistics.ID, ClientCommand.ID), tuple(NATIVE['packets'].values()))
        self.assertEqual(ClientCommand.read(PacketReader(REQUEST)).action, statistics_data().request)
        self.assertEqual(body(Statistics(tuple(map(tuple, NATIVE['sample_rows'])))).hex(), NATIVE['sample_hex'])
        self.assertEqual(body(Statistics(())).hex(), NATIVE['empty_hex'])
        self.assertEqual(statistics_data().limits, tuple(NATIVE['value_limits']))
        for category, limit in enumerate(NATIVE['value_limits']):
            self.assertEqual(rows(body(Statistics(((category, limit - 1, MAX_STATISTIC),)))),
                             [(category, limit - 1, MAX_STATISTIC)])
            with self.assertRaises(ValueError):
                body(Statistics(((category, limit, 1),)))
        for row in ((9, 0, 0), (8, -1, 1), (8, 0, MAX_STATISTIC + 1), (False, 0, 0), (8, 0, -1)):
            with self.assertRaises(ValueError):
                body(Statistics((row,)))


class StatisticsTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('stats', PlatformGenerator(radius=16), game_mode=0)
        self.connections = []
        self.tick = 0

    async def asyncTearDown(self):
        for connection in self.connections:
            await connection.play.on_close()
            await connection.close()
        await self.server.shutdown()

    def install(self, **options):
        stats = StatisticsModule(clock=lambda: self.tick, **options)
        return stats, self.server.install(stats)

    async def player(self, name, *, writer=None):
        connection = Connection(self.server, asyncio.StreamReader(), writer if writer is not None else Writer())
        connection.set_state(State.PLAY)
        connection.username, connection.uuid = name, offline_uuid(name)
        connection.entity_id = self.server.next_entity_id()
        play = connection.play
        play.instance, play.joined = self.world, True
        play.x, play.y, play.z, play.on_ground = .5, 64., .5, True
        play.player.game_mode = 0
        play.tracker.update(0, 0, 2)
        play._confirmed_center, play._confirmed_radius = (0, 0), 2
        self.world.players.add(play.player)
        self.connections.append(connection)
        await self.server.events.emit(PlayerJoinEvent(play.player))
        return play.player

    async def send(self, player, packet):
        return await self.server.events.emit(PacketReceiveEvent(player.connection, packet))

    async def test_profile_entry_limits_lru_and_duplicate_connection_isolation(self):
        stats, handle = self.install(max_profiles=2, max_entries=2)
        active = await self.player('Active')
        oldest = await self.player('Old')
        duplicate = await self.player('Active')
        self.assertTrue(stats.add(active, 'minecraft:mined', 'minecraft:stone', MAX_STATISTIC + 10))
        self.assertTrue(stats.add(active, 0, 1))
        self.assertEqual(stats.value(active, 'mined', 'stone'), MAX_STATISTIC)
        self.assertEqual(stats.value(duplicate, 'mined', 'stone'), 0)
        self.assertFalse(stats.add(duplicate, 'mined', 'stone'))
        with self.assertRaises(ValueError):
            stats.add(active, 'custom', 'invalid')
        with self.assertRaises(ValueError):
            stats.add(active, 'used', 'stick', False)
        self.assertTrue(stats.add(active, 'used', 'stick'))
        self.assertFalse(stats.add(active, 'used', 'iron_pickaxe'))
        self.assertTrue(stats.reset(active, 'used', 'stick'))
        self.assertTrue(stats.add(oldest, 'used', 'bow', 9))
        overflow = await self.player('New')
        self.assertFalse(stats.add(overflow, 'used', 'stick'))
        writer = overflow.connection.writer
        await self.send(overflow, ClientCommand(1))
        self.assertEqual(bytes(writer.data), b'\x02\x03\x00')
        await oldest.connection.play.on_close()
        await self.send(overflow, ClientCommand(1))
        self.assertTrue(stats.add(overflow, 'used', 'stick'))
        self.assertFalse(stats._offline)
        self.assertEqual(stats.value(active, 'mined', 'stone'), MAX_STATISTIC)
        handle.uninstall()
        self.assertFalse(stats._active or stats._offline or hasattr(self.server, '_statistics_service'))
        result = await self.send(active, ClientCommand(1))
        self.assertFalse(result.cancelled)

    async def test_elapsed_ticks_settle_on_state_changes_without_tasks(self):
        before = asyncio.all_tasks()
        stats, _ = self.install()
        player = await self.player('Sleeper')
        self.tick = 30
        note_sleep(player, True)
        self.tick = 70
        self.assertEqual(stats.value(player, 'custom', 'time_since_rest'), 0)
        note_sleep(player, False)
        self.tick = 80
        await self.server.events.emit(PlayerDeathEvent(player, 'minecraft:generic', None, 'death'))
        self.tick = 90
        self.assertEqual(stats.value(player, 'custom', 'time_since_death'), 0)
        self.assertEqual(stats.value(player, 'custom', 'time_since_rest'), 10)
        await self.server.events.emit(PlayerRespawnedEvent(player))
        self.tick = 110
        self.assertEqual(stats.value(player, 'custom', 'play_time'), 110)
        self.assertEqual(stats.value(player, 'custom', 'total_world_time'), 110)
        self.assertEqual(stats.value(player, 'custom', 'time_since_death'), 20)
        self.assertEqual(stats.value(player, 'custom', 'sleep_in_bed'), 1)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_queued_write_preserves_concurrent_changes_and_cancelled_snapshot(self):
        class GatedWriter(Writer):
            def __init__(self):
                super().__init__(stall=True)
                self.entered, self.release = asyncio.Event(), asyncio.Event()

            async def drain(self):
                if self.stall:
                    self.entered.set()
                    await self.release.wait()

        stats, _ = self.install()
        writer = GatedWriter()
        player = await self.player('Writer', writer=writer)
        key = stats.data.key('crafted', 'glass_bottle')
        stats.add(player, 'crafted', 'glass_bottle', 5)
        pending = asyncio.create_task(self.send(player, ClientCommand(1)))
        await asyncio.wait_for(writer.entered.wait(), 1)
        stats.add(player, 'crafted', 'glass_bottle', 2)
        writer.release.set()
        await pending
        self.assertEqual(stats._session(player).dirty, {key})

        writer.entered.clear()
        writer.release.clear()
        pending = asyncio.create_task(self.send(player, ClientCommand(1)))
        await asyncio.wait_for(writer.entered.wait(), 1)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertEqual(stats._session(player).dirty, {key})
        writer.stall = False
        await self.send(player, ClientCommand(1))
        self.assertEqual(stats.value(player, 'crafted', 'glass_bottle'), 7)
        self.assertFalse(stats._session(player).dirty)

    async def test_committed_placement_mining_crafting_processing_drop_and_partial_pickup(self):
        clock = Clock()
        inventory = PlayerInventoryModule()
        items = ItemEntitiesModule(inventory, auto_tick=False, physics=False, clock=clock)
        survival = SurvivalModule(inventory, items, auto_tick=False, clock=clock)
        crafting = CraftingModule(inventory)
        processing = ProcessingModule(inventory, auto_tick=False, clock=clock)
        for module in (inventory, items, survival, crafting, processing):
            self.server.install(module)
        stats, _ = self.install()
        player = await self.player('Worker')
        inv = inventory.inventories[player]

        await inventory.set_item(player, 36, inventory.item('stone', 2))
        placement = UseItemOn(0, (2, 63, 0), 1, (.5, 1., .5), False, False, 1)
        unsubscribe = self.server.events.on(BlockPlaceEvent, lambda e: setattr(e, 'cancelled', True))
        await self.send(player, placement)
        unsubscribe()
        self.assertEqual(stats.value(player, 'used', 'stone'), 0)
        await self.send(player, placement)
        self.assertEqual(stats.value(player, 'used', 'stone'), 1)
        self.assertEqual(inv.held.count, 1)

        pick = inventory.item('iron_pickaxe')
        await inventory.set_item(player, 36, pick.with_damage(inventory.data.item_info(pick.item_id)[0] - 1))
        await self.send(player, PlayerDigging(0, (2, 64, 0), 1, 2))
        clock.advance(survival.miners[player].duration + .001)
        await self.send(player, PlayerDigging(2, (2, 64, 0), 1, 3))
        self.assertEqual(stats.value(player, 'mined', 'stone'), 1)
        self.assertEqual(stats.value(player, 'broken', 'iron_pickaxe'), 1)
        self.world.set_block(2, 64, 0, 1)
        await self.send(player, PlayerDigging(0, (2, 64, 0), 1, 4))
        clock.advance(survival.miners[player].duration + .001)
        await self.send(player, PlayerDigging(2, (2, 64, 0), 1, 5))
        self.assertEqual(self.world.get_block(2, 64, 0), 0)
        self.assertEqual(stats.value(player, 'mined', 'stone'), 1)

        await inventory.set_item(player, 1, inventory.item('oak_log', 2))
        unsubscribe = self.server.events.on(CraftEvent, lambda e: setattr(e, 'cancelled', True))
        await self.send(player, ContainerClick(0, inv.state, 0, 0, 1))
        unsubscribe()
        self.assertEqual(stats.value(player, 'crafted', 'oak_planks'), 0)
        await self.send(player, ContainerClick(0, inv.state, 0, 0, 1))
        self.assertEqual(stats.value(player, 'crafted', 'oak_planks'), 8)

        furnace = processing.create()
        await processing.set_item(furnace, 2, inventory.item('iron_ingot', 3))
        self.assertEqual(stats.value(player, 'crafted', 'iron_ingot'), 0)
        await processing.open(player, furnace)
        session = processing._sessions[player]
        await self.send(player, ContainerClick(session.window, session.state, 2, 0, 1))
        self.assertEqual(stats.value(player, 'crafted', 'iron_ingot'), 3)
        await processing.close_player(player)

        await inventory.set_item(player, 36, inventory.item('apple', 3))
        drop = PlayerDigging(3, (0, 0, 0), 0, 6)
        unsubscribe = self.server.events.on(ItemDropEvent, lambda e: setattr(e, 'cancelled', True))
        await self.send(player, drop)
        unsubscribe()
        self.assertEqual(stats.value(player, 'dropped', 'apple'), 0)
        await self.send(player, drop)
        self.assertEqual(stats.value(player, 'dropped', 'apple'), 3)
        self.assertEqual(stats.value(player, 'custom', 'drop'), 1)

        inv.slots[9:45] = [inventory.item('stone', 64)] * 36
        inv.slots[36] = inventory.item('apple', 62)
        inv.bump()
        item = await items.spawn(self.world, inventory.item('apple', 5), player.position, pickup_delay=0)
        unsubscribe = self.server.events.on(ItemPickupEvent, lambda e: setattr(e, 'cancelled', True))
        self.assertFalse(await items.pickup(player, item))
        unsubscribe()
        self.assertEqual(stats.value(player, 'picked_up', 'apple'), 0)
        self.assertTrue(await items.pickup(player, item))
        self.assertEqual((inv.held.count, item.stack.count, stats.value(player, 'picked_up', 'apple')), (64, 3, 2))


class StatisticsTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_requests_deltas_kill_credit_and_reconnect(self):
        server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=8))
        world = server.create_instance('stats', PlatformGenerator(radius=16), game_mode=0)
        server.default_instance = world
        vitals = VitalsModule()
        entities = LivingEntitiesModule()
        stats = StatisticsModule(vitals=vitals, clock=lambda: 0)
        for module in (vitals, entities, stats):
            server.install(module)
        server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await server.start()
        self.addAsyncCleanup(server.shutdown)
        port = listener.sockets[0].getsockname()[1]

        async def connect():
            client = await RecordingClient.open(port)
            self.addAsyncCleanup(client.close)
            await client.configure('Collector')
            await client.load()
            await client.barrier()
            return client, next(iter(world.players))

        async def request(client):
            start = len(client.packets)
            await client.send(ClientCommand.ID, REQUEST)
            return rows(await client.until('statistics', start=start))

        client, player = await connect()
        self.assertFalse(any(name == 'statistics' for name, _ in client.packets))
        unsub = server.events.on(PacketReceiveEvent, lambda e: setattr(e, 'cancelled', True)
                                  if isinstance(e.packet, ClientCommand) else None, priority=-200)
        await client.send(ClientCommand.ID, REQUEST)
        await client.barrier()
        unsub()
        self.assertFalse(any(name == 'statistics' for name, _ in client.packets))

        for category, value, total in NATIVE['sample_rows']:
            self.assertTrue(stats.add(player, category, value, total))
        expected = sorted(map(tuple, NATIVE['sample_rows']))
        self.assertEqual(await request(client), expected)
        self.assertEqual(await request(client), [])

        zombie = await entities.spawn(world, 'zombie', (2.5, 64., .5), max_health=1.)
        self.assertTrue(await entities.damage(zombie, 2., attacker=player))
        self.assertFalse(await entities.damage(zombie, 2., attacker=player))
        killer = await entities.spawn(world, 'zombie', (3.5, 64., .5))
        self.assertTrue(await vitals.damage(player, 99., attacker=killer))
        self.assertTrue(stats.reset(player, 'mined', 'stone'))
        delta = dict(((category, value), total) for category, value, total in await request(client))
        custom = stats.data.custom
        self.assertEqual(delta, {
            (0, 1): 0, (6, zombie.kind.id): 128, (7, killer.kind.id): 1,
            (8, custom['deaths']): 129, (8, custom['mob_kills']): 1,
            (8, custom['time_since_rest']): 0, (8, custom['time_since_death']): 0,
        })
        leave = asyncio.Event()
        server.events.on(PlayerLeaveEvent, lambda e: leave.set())
        await client.close()
        await asyncio.wait_for(leave.wait(), 3)
        client, reconnected = await connect()
        self.assertIsNot(reconnected, player)
        restored = dict(((category, value), total) for category, value, total in await request(client))
        self.assertEqual(restored[(8, custom['leave_game'])], 1)
        self.assertEqual(restored[(6, zombie.kind.id)], 128)
        self.assertEqual(restored[(8, custom['deaths'])], 129)
        self.assertEqual(await request(client), [])
