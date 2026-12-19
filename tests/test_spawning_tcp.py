import asyncio
import unittest
from unittest.mock import patch

from mcserver import NaturalSpawnEvent
from mcserver.protocol.buffer import PacketReader
from mcserver.world.clock import WorldClock
from mcserver.modules.lighting import LightingModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.zombies import ZombieModule
from mcserver.modules.spawning import ZombieSpawningModule
import test_entities as fixtures
from test_spawning import Lottery


def decode_clock(body):
    reader=PacketReader(body);age=reader.read_long();count=reader.read_varint();updates=[]
    for _ in range(count):updates.append((reader.read_varint(),reader.read_varlong(),reader.read_float(),reader.read_float()))
    if reader.remaining():raise AssertionError('time packet trailing bytes')
    return age,updates


class ClockTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.EntityNetworkTests.asyncSetUp
    asyncTearDown=fixtures.EntityNetworkTests.asyncTearDown
    client=fixtures.EntityNetworkTests.client

    async def test_end_join_sends_its_sent_registry_clock_id(self):
        world=self.server.create_instance('end',dimension='minecraft:the_end',biome='minecraft:the_end')
        self.server.default_instance=world;client=await fixtures.RecordingClient.open(self.port);self.clients.append(client)
        await client.configure('Alpha');await client.load(sections=world.encoder.section_count);await client.barrier()
        rows=[decode_clock(body) for name,body in client.packets if name=='update_time']
        self.assertEqual(rows[0][1],[(world.encoder.world_clock_id,6000,0.,0.)])
        self.assertEqual(world.encoder.world_clock_id,self.server.registries.index_of('minecraft:world_clock','minecraft:the_end'))

    async def test_nether_join_sends_empty_clock_update_map(self):
        world=self.server.create_instance('nether',dimension='minecraft:the_nether',biome='minecraft:nether_wastes')
        self.server.default_instance=world;client=await fixtures.RecordingClient.open(self.port);self.clients.append(client)
        await client.configure('Alpha');await client.load(sections=world.encoder.section_count);await client.barrier()
        rows=[decode_clock(body) for name,body in client.packets if name=='update_time']
        self.assertEqual(rows[0][1],[])

    async def test_late_join_gets_projected_total_partial_and_float32_rate(self):
        self.world._time=WorldClock(18000,source=self.clock);self.clock.advance(2.125)
        client=await self.client()
        rows=[decode_clock(body) for name,body in client.packets if name=='update_time']
        self.assertGreaterEqual(rows[0][0],0)
        self.assertEqual(rows[0][1],[(self.world.encoder.world_clock_id,18042,.5,1.)])

    async def test_set_time_publishes_new_frozen_snapshot(self):
        client=await self.client();start=len(client.packets)
        await asyncio.sleep(.06);age=self.server.game_time;self.assertGreater(age,0)
        await self.world.set_time(18000,rate=0.);await client.barrier()
        rows=[decode_clock(body) for name,body in client.packets[start:] if name=='update_time']
        self.assertGreaterEqual(rows[-1][0],age)
        self.assertEqual(rows[-1][1],[(self.world.encoder.world_clock_id,18000,0.,0.)])


class SpawningTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown=fixtures.EntityNetworkTests.asyncTearDown
    client=fixtures.EntityNetworkTests.client
    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        self.motion=LivingPhysicsModule(self.entities,auto_tick=False);self.server.install(self.motion)
        self.zombies=ZombieModule(self.motion,self.vitals,auto_tick=False);self.server.install(self.zombies)
        self.light=LightingModule(self.world);self.server.install(self.light)
        self.spawner=ZombieSpawningModule(self.zombies,self.light,self.world,auto_tick=False,random_source=Lottery())
        self.spawn_handle=self.server.install(self.spawner);self.world.time_of_day=18000

    async def test_real_native_light_spawn_and_remove_frames(self):
        client=await self.client();player=next(iter(self.world.players));start=len(client.packets)
        entity=await self.spawner.try_spawn(player,(30,64,0));await client.barrier()
        self.assertIsNotNone(entity)
        spawns=[fixtures.parse_spawn(body) for name,body in client.packets[start:] if name=='spawn_entity']
        self.assertTrue(any(row['id']==entity.entity_id and row['position']==(30.5,64.,.5) for row in spawns))
        await self.spawn_handle.aclose();await client.barrier()
        removed=[]
        for name,body in client.packets[start:]:
            if name=='entity_destroy':
                reader=PacketReader(body);removed.extend(reader.read_varint() for _ in range(reader.read_varint()))
        self.assertIn(entity.entity_id,removed);self.assertTrue(self.entity.alive)

    async def test_daytime_sends_no_natural_spawn_frame(self):
        client=await self.client();player=next(iter(self.world.players));start=len(client.packets)
        self.world.time_of_day=6000
        self.assertIsNone(await self.spawner.try_spawn(player,(30,64,0)));await client.barrier()
        self.assertFalse(any(name=='spawn_entity' for name,_ in client.packets[start:]))

    async def test_hook_transfer_prevents_old_instance_spawn(self):
        client=await self.client();player=next(iter(self.world.players));other=self.server.create_instance('other')
        async def transfer(event):
            self.world.players.remove(player);player._handler.instance=other;other.players.add(player)
        self.server.events.on(NaturalSpawnEvent,transfer)
        self.assertIsNone(await self.spawner.try_spawn(player,(30,64,0)))
        self.assertFalse(self.spawner._owned);self.assertEqual(self.spawner._pending,0)


class PresetSpawnTests(unittest.IsolatedAsyncioTestCase):
    async def test_stationary_gamemode_switch_spawns_then_bucket_flows(self):
        from mcserver import CommandEvent, Server
        from mcserver.__main__ import _resolve_app_config
        from mcserver.presets import install_vanilla_preset
        from mcserver.protocol.buffer import PacketWriter
        from mcserver.protocol.packets.gameplay import UseItem
        from mcserver.protocol.packets.play import ChatCommand
        from test_interactions import parse_changes
        from test_items import spawn as decode_spawn
        from test_visibility import RecordingClient

        class SurfaceRoll(Lottery):
            # A savanna column 31 blocks west and 2 south of the seed 42 spawn.
            def __init__(self):
                self.axis = 0

            def randint(self, low, high):
                if low == -32:
                    self.axis += 1
                    return -31 if self.axis % 2 else 2
                return high

        cfg = _resolve_app_config(['--host', '127.0.0.1', '--port', '0',
                                   '--seed', '42', '--view-distance', '2',
                                   '--time', '18000'])
        server = Server(cfg.server)
        self.addAsyncCleanup(server.shutdown)
        demo = install_vanilla_preset(server, world=cfg.world, gameplay=cfg.gameplay,
                                      permissions=cfg.permissions)
        await demo.prepare()
        world = demo.lobby
        spawner = server.service('spawning')
        spawner.random = SurfaceRoll()
        spawner.radius = 32
        spawner.groups = 1
        async def barrier(event):
            if event.command == 'barrier':
                await event.player.send_message('barrier')

        server.events.on(CommandEvent, barrier)
        listener = await server.start()
        client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure('Alice')
        await client.load()
        await client.barrier()
        player, = world.players
        self.assertTrue(player.has_chunk(-2, -1))
        self.assertEqual(player.game_mode, 1)
        self.assertIsNone(spawner._worker)
        start = len(client.packets)
        await client.send(ChatCommand.ID, PacketWriter().write_string('gamemode survival').getvalue())
        await asyncio.wait_for(client.until('system_chat', lambda body: b'Survival' in body, start), 5)

        def natural_zombie(body):
            identity = PacketReader(body).read_varint()
            return any(e.entity_id == identity and e.kind.name == 'zombie' for e in spawner._owned)

        packet = await asyncio.wait_for(client.until('spawn_entity', natural_zombie, start), 5)
        self.assertEqual(decode_spawn(packet)['position'], (-30.5, 65., -9.5))
        self.assertIsNone(spawner.worker_error)
        inventory = server.service('inventory')
        water = server.service('fluids')
        await inventory.set_item(player, 36, inventory.item('water_bucket'))
        start = len(client.packets)
        await client.send(UseItem.ID, PacketWriter().write_varint(0).write_varint(1)
                          .write_float(0.).write_float(60.).getvalue())

        def first_spread(body):
            changes = parse_changes([('block_change', body)])
            return (0, 64, -10) in changes and water.rules.level(changes[0, 64, -10]) == 1

        await asyncio.wait_for(client.until('block_change', first_spread, start), 5)
        changes = parse_changes(client.packets[start:])
        self.assertEqual(water.rules.level(changes[0, 64, -11]), 0)
        self.assertEqual(water.rules.level(changes[0, 64, -10]), 1)
        self.assertEqual(world.get_block(0, 64, -10), changes[0, 64, -10])
        self.assertIsNone(water.worker_error)
        self.assertFalse(water.paused_reason)
