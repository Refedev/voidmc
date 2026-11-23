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
