import asyncio
import struct
import unittest

from mcserver import Server,ServerConfig,PlatformGenerator,CommandEvent,PlayerLoginEvent
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.play import (SetPlayerPosition,SetPlayerPositionAndRotation,
    SetPlayerRotation,SetPlayerOnGround,ConfirmTeleportation)
from test_visibility import RecordingClient
from test_vitals import Clock,health


class PlayerMotionTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=64),game_mode=0)
        self.server.default_instance=self.world
        self.clock=Clock();self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.motion=PlayerMotionModule(self.vitals);self.handle=self.server.install(self.motion)
        async def barrier(event):await event.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[]

    async def asyncTearDown(self):
        for client in self.clients:await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections);self.assertFalse(self.motion._states)
        self.assertFalse(self.server._tasks);self.assertFalse(self.world.players)

    async def client(self,spawn=(.5,64.,.5),mode=0):
        remove=self.server.events.on(PlayerLoginEvent,lambda e:(setattr(e,'spawn',spawn),setattr(e,'game_mode',mode)))
        c=await RecordingClient.open(self.port);self.clients.append(c);await c.configure('Motion'+str(len(self.clients)))
        await c.load();await c.barrier();remove()
        p=next(p for p in self.world.players if p.username=='Motion'+str(len(self.clients)))
        return c,p

    async def move(self,c,position,flags=0):
        await c.send(SetPlayerPosition.ID,struct.pack('>dddB',*position,flags))

    async def correction(self,c,start):
        body=await c.until('position',start=start);r=PacketReader(body)
        identity=r.read_varint();position=tuple(r.read_double() for _ in range(3))
        velocity=tuple(r.read_double() for _ in range(3));yaw,pitch=r.read_float(),r.read_float();flags=r.read_int()
        self.assertEqual(velocity,(0.,0.,0.));self.assertEqual(flags,0);self.assertFalse(r.remaining())
        await c.send(ConfirmTeleportation.ID,PacketWriter().write_varint(identity).getvalue());return position

    async def test_wire_wall_tunnel_is_corrected_then_normal_walk_resumes(self):
        c,p=await self.client()
        for y in range(64,67):self.world.set_block(1,y,0,1)
        start=len(c.packets);await self.move(c,(2.5,64.,.5),1)
        self.assertEqual(await self.correction(c,start),(.5,64.,.5))
        await self.move(c,(.6,64.,.5));await c.barrier()
        self.assertEqual(p.position,(.6,64.,.5));self.assertTrue(p.on_ground)

    async def test_ground_claims_do_not_stop_a_fall_and_landing_uses_native_floor(self):
        c,p=await self.client((.5,68.9,.5))
        await self.move(c,(.5,67.,.5),1)
        await c.send(SetPlayerRotation.ID,struct.pack('>ffB',90.,0.,1))
        await c.send(SetPlayerOnGround.ID,b'\1');await c.barrier()
        self.assertFalse(p.on_ground);self.assertAlmostEqual(self.motion.fall_distance(p),1.9,places=5)
        start=len(c.packets);await self.move(c,(.5,64.,.5),0);await c.barrier()
        self.assertTrue(p.on_ground);self.assertEqual(self.vitals.get(p).health,19.)
        self.assertEqual(health(await c.until('update_health',start=start))[0],19.)

    async def test_chunk_streaming_after_legal_movement_keeps_ack_contract(self):
        c,p=await self.client()
        for i in range(1,31):await self.move(c,(.5+i*.5,64.,.5))
        await c.barrier();start=len(c.packets)
        await self.move(c,(16.5,64.,.5))
        chunks,sizes,_=await c.load(5);await c.barrier()
        self.assertEqual(p.position,(16.5,64.,.5));self.assertEqual(len(chunks),5);self.assertEqual(sum(sizes),5)
        self.assertEqual(sum(n=='unload_chunk' for n,_ in c.packets[start:]),5)
        self.assertTrue(p.has_chunk(3,0));self.assertFalse(p.has_chunk(-2,0))

    async def test_same_position_teleport_resets_fall_and_requires_ack(self):
        c,p=await self.client((.5,72.,.5));await self.move(c,(.5,68.,.5));await c.barrier()
        self.assertEqual(self.motion.fall_distance(p),4.)
        start=len(c.packets);await p.teleport(*p.position)
        await c.send(SetPlayerRotation.ID,struct.pack('>ffB',80.,10.,1));await c.barrier()
        self.assertEqual(p.rotation,(0.,0.));self.assertFalse(p.on_ground)
        self.assertEqual(await self.correction(c,start),(.5,68.,.5))
        await self.move(c,(.5,64.,.5));await c.barrier();self.assertEqual(self.vitals.get(p).health,19.)

    async def test_spectator_passes_shapes_and_module_removal_restores_transport_only(self):
        c,p=await self.client(mode=3)
        self.world.set_block(1,64,0,1);await self.move(c,(2.5,64.,.5));await c.barrier()
        self.assertEqual(p.position,(2.5,64.,.5))
        await self.handle.aclose();p.game_mode=0;await self.move(c,(10.5,64.,.5));await c.barrier()
        self.assertEqual(p.position,(10.5,64.,.5));self.assertFalse(self.motion._states)

    async def test_position_and_rotation_packet_cannot_jump_a_hundred_blocks(self):
        c,p=await self.client();start=len(c.packets)
        await c.send(SetPlayerPositionAndRotation.ID,struct.pack('>dddffB',100.5,64.,.5,90.,0.,1))
        self.assertEqual(await self.correction(c,start),(.5,64.,.5));await c.barrier()
        self.assertEqual(p.position,(.5,64.,.5));self.assertEqual(self.motion.rejections,1)
