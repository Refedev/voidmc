import asyncio
import struct
import unittest
from unittest.mock import patch

from mcserver import Server,ServerConfig
from mcserver.world.clock import WorldClock
from mcserver.protocol.packets.play import UpdateTime
from mcserver.protocol.buffer import PacketWriter
from test_survival import Clock
import test_entities as fixtures


class ClockTests(unittest.TestCase):
    def test_projection_fraction_rate_freeze_and_rebase(self):
        source=Clock();clock=WorldClock(6000,source=source)
        source.advance(.125);self.assertEqual(clock.snapshot(),(6002,.5,1.))
        clock.set_rate(0.);source.advance(100.)
        self.assertEqual(clock.snapshot(),(6002,.5,0.))
        clock.set_ticks(18000);clock.set_rate(2.);source.advance(.125)
        self.assertEqual(clock.snapshot(),(18005,0.,2.))

    def test_reverse_and_large_integer_ticks_keep_fractional_precision(self):
        source=Clock();clock=WorldClock(1<<62,source=source)
        source.advance(.025);self.assertEqual(clock.snapshot(),(1<<62,.5,1.))
        clock.set_ticks(0);clock.set_rate(-1.);source.advance(.025)
        self.assertEqual(clock.snapshot(),(-1,.5,-1.))

    def test_rejected_clock_values_do_not_mutate(self):
        clock=WorldClock(10,0.)
        for value in (True,1.5,1<<63):
            with self.assertRaises(ValueError):clock.set_ticks(value)
        for value in (True,float('inf'),float('nan'),1025):
            with self.assertRaises(ValueError):clock.set_rate(value)
        self.assertEqual(clock.snapshot(),(10,0.,0.))

    def test_native_clock_network_state_field_fixture(self):
        packet=UpdateTime(0,0,-1,.5,-1.);writer=PacketWriter();packet.write(writer)
        # Native long age +1 registry map entry +clock0 +signedVarLong-1 +twoFLOATs.
        expected=bytes(8)+bytes((1,0))+bytes.fromhex('ffffffffffffffffff01')+struct.pack('>ff',.5,-1.)
        self.assertEqual(writer.getvalue(),expected)

    def test_no_default_clock_sends_an_empty_native_update_map(self):
        writer=PacketWriter();UpdateTime(99,None,6000).write(writer)
        self.assertEqual(writer.getvalue(),struct.pack('>q',99)+b'\0')


class InstanceClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_game_age_advances_during_listening_and_freezes_after_shutdown(self):
        server=Server(ServerConfig(host='127.0.0.1',port=0));self.assertEqual(server.game_time,0)
        await server.start()
        try:
            await asyncio.sleep(.06);age=server.game_time;self.assertGreater(age,0)
        finally:await server.shutdown()
        stopped=server.game_time;self.assertGreaterEqual(stopped,age)
        await asyncio.sleep(.06);self.assertEqual(server.game_time,stopped)

    async def test_dimension_uses_sent_default_clock_including_no_clock(self):
        server=Server();end=server.create_instance('end',dimension='minecraft:the_end')
        nether=server.create_instance('nether',dimension='minecraft:the_nether')
        self.assertEqual(end.encoder.world_clock_id,server.registries.index_of('minecraft:world_clock','minecraft:the_end'))
        self.assertIsNone(nether.encoder.world_clock_id);await server.shutdown()

    async def test_frozen_instance_and_advancing_instance_have_no_background_tasks(self):
        server=Server();world=server.create_instance('world');before=set(asyncio.all_tasks())
        self.assertEqual(world.time_snapshot(),(6000,0.,0.));self.assertIsInstance(world._time,int)
        source=Clock();world._time=WorldClock(6000,source=source)
        source.advance(.075);self.assertEqual(world.time_of_day,6001)
        self.assertEqual(world.time_snapshot(),(6001,.5,1.))
        await world.set_time(18000,rate=0.);source.advance(100)
        self.assertEqual(world.time_snapshot(),(18000,0.,0.));self.assertEqual(before,set(asyncio.all_tasks()))
        await server.shutdown()


class ClockPublishTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.EntityStoreTests.asyncSetUp
    asyncTearDown=fixtures.EntityStoreTests.asyncTearDown
    player=fixtures.EntityStoreTests.player

    async def test_newer_broadcast_supersedes_old_value_for_remaining_peers(self):
        alpha=await self.player();beta=await self.player('Beta');seen={alpha.connection:[],beta.connection:[]}
        original=fixtures.Connection.send;changed=False
        async def send(connection,packet):
            nonlocal changed
            if isinstance(packet,UpdateTime):seen[connection].append(packet.total_ticks)
            await original(connection,packet)
            if isinstance(packet,UpdateTime) and packet.total_ticks==12000 and not changed:
                changed=True;await self.world.set_time(18000)
        with patch.object(fixtures.Connection,'send',send):await self.world.set_time(12000)
        self.assertEqual(sorted(seen.values()),[[12000,18000],[18000]])
        self.assertEqual(self.world.time_of_day,18000)
