"""Generated stronghold geometry, native Java steering, and live Ender Eye use."""
import asyncio
import json
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.creative import CreativeModule
from mcserver.modules.end_portals import EndPortalModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.statistics import StatisticsModule
from mcserver.modules.throwables import ThrowablesModule, EYE_OF_ENDER_TYPE
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import UseItem, UseItemOn, read_position, write_position
from mcserver.protocol.packets.play import SetPlayerPositionAndRotation
from mcserver.world.end_portal import END_ARRIVAL, EndPortalGeometry, EndPortalSquare
from mcserver.world.ender_eye import fly, signal_target
from mcserver.world.landscape import LandscapeGenerator
from mcserver.world import structures
from test_end_portals import end_world
from test_visibility import RecordingClient, parse_spawn

NATIVE = json.loads((Path(__file__).parent/'data/ender_eye_native.json').read_bytes())


class EyeRulesTests(unittest.TestCase):
    def test_native_target_and_velocity_including_twelve_block_boundary(self):
        self.assertEqual(NATIVE['entity'], EYE_OF_ENDER_TYPE)
        for origin, destination, target, frames in NATIVE['cases']:
            with self.subTest(origin=origin):
                eye = SimpleNamespace(x=origin[0], y=origin[1], z=origin[2], vx=0., vy=0., vz=0.,
                                      target=signal_target(*origin, tuple(destination)))
                for a,b in zip(eye.target, target):
                    self.assertAlmostEqual(a,b,places=12)
                tick = 0
                for age, pos, velocity in frames:
                    while tick < age:
                        fly(eye)
                        tick += 1
                    for a,b in zip((eye.x,eye.y,eye.z,eye.vx,eye.vy,eye.vz),pos+velocity):
                        self.assertAlmostEqual(a,b,places=11)

    def test_directly_above_target_has_finite_vertical_flight(self):
        eye = SimpleNamespace(x=3., y=80., z=-4., vx=0., vy=0., vz=0., target=(3,-15,-4))
        for _ in range(81):
            fly(eye)
        self.assertEqual((eye.x,eye.z),(3.,-4.))
        self.assertTrue(math.isfinite(eye.y) and eye.y<80.)

    def test_every_located_stronghold_has_twelve_frames_in_sample_and_chunk(self):
        server = Server()
        g = LandscapeGenerator(seed=42)
        world = server.create_instance('eyes', g)
        geometry = EndPortalGeometry()
        with patch.object(structures, '_build_stronghold', side_effect=AssertionError('eager structure')), \
                patch.object(LandscapeGenerator, 'generate', side_effect=AssertionError('eager chunk')):
            self.assertEqual(structures.nearest_structure(g,0,0,'stronghold'),('stronghold',833,-15,-26))
        centers = structures._stronghold_centers(g.seed)
        self.assertEqual(len(centers),9)
        for *_,sx,sy,sz in centers:
            _,x,y,z = structures.nearest_structure(g,sx,sz,'stronghold')
            square = EndPortalSquare((x,y,z))
            chunks = {}
            for pos, facing in square.frame():
                a,b,c = pos
                key = a//16,c//16
                if key not in chunks:
                    chunks[key] = g.generate(*key,world.encoder)
                actual = chunks[key].get_block(a&15,b,c&15)
                self.assertIn(actual,geometry.frames[facing],pos)
                self.assertEqual(g.get_block(*pos,world.encoder),actual)
            self.assertEqual(g.get_block(x,y,z,world.encoder),0)
            self.assertEqual(g.get_block(x,y-2,z,world.encoder),interaction_data().by_name['lava'].default)


class FlatLandscape(LandscapeGenerator):
    """Use a flat spawn for transport checks and retain the real seed index."""
    platform = PlatformGenerator(radius=128)

    def generate(self,*args):
        return self.platform.generate(*args)

    def get_block(self,*args):
        return self.platform.get_block(*args)


class EyeNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server = self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.world = server.create_instance('home',FlatLandscape(42),game_mode=0)
        server.default_instance = self.world
        self.inv = PlayerInventoryModule(creative_starter=False)
        self.vitals = VitalsModule()
        self.stats = StatisticsModule()
        self.items = ItemEntitiesModule(self.inv,max_items=1,auto_tick=False,physics=False)
        self.throws = ThrowablesModule(self.inv,self.vitals,max_projectiles=1,auto_tick=False)
        for mod in (self.inv,self.vitals,self.stats,self.items):
            server.install(mod)
        self.handle = server.install(self.throws)
        self.throws.rng.randrange = lambda n: 1
        self.seq = 0
        server.events.on(CommandEvent,lambda e:e.player.send_message('barrier'))
        self.port = (await server.start()).sockets[0].getsockname()[1]
        self.addAsyncCleanup(server.shutdown)

    async def connect(self,name='Scout'):
        c = await RecordingClient.open(self.port)
        self.addAsyncCleanup(c.close)
        await c.configure(name)
        await c.load()
        await c.barrier()
        return c,next(p for p in self.world.players if p.username==name)

    async def use(self,c,hand=0,pitch=0.):
        start = len(c.packets)
        self.seq += 1
        w = PacketWriter().write_varint(hand).write_varint(self.seq).write_float(0.).write_float(pitch)
        await c.send(UseItem.ID,w.getvalue())
        await c.barrier()
        frames = c.packets[start:]
        acks = [PacketReader(b).read_varint() for n,b in frames if n=='acknowledge_player_digging']
        self.assertEqual(acks,[self.seq])
        return frames

    async def test_offhand_survival_flight_late_observer_and_item_return(self):
        c,p = await self.connect()
        stack = self.inv.item('ender_eye',2)
        self.assertEqual(stack.item_id,NATIVE['item'])
        await self.inv.set_item(p,45,stack)
        frames = await self.use(c,hand=1)
        spawn, = [parse_spawn(b) for n,b in frames if n=='spawn_entity']
        eye, = self.throws._projectiles.values()
        self.assertEqual(spawn['id'],eye.entity_id)
        self.assertEqual(spawn['type'],NATIVE['entity'])
        self.assertEqual(spawn['position'],(.5,64.+NATIVE['height']/2,.5))
        self.assertEqual(eye.target,signal_target(*spawn['position'],(833,-15,-26)))
        self.assertEqual(self.inv.inventories[p].slots[45],stack.with_count(1))
        self.assertEqual(self.stats.value(p,'used','ender_eye'),1)
        self.assertTrue(any(b'entity.ender_eye.launch' in b for _,b in frames))
        self.assertEqual(self.items._reserved,1)
        await self.throws.step()
        start = len(c.packets)
        late,q = await self.connect('Late')
        await self.throws.step()
        await late.barrier()
        self.assertIn(q,eye.viewers)
        self.assertTrue(any(n=='spawn_entity' for n,b in late.packets))
        for _ in range(78):
            await self.throws.step()
        await c.barrier()
        self.assertEqual(eye.age,80)
        last = [b for n,b in c.packets[start:] if n=='sync_entity_position'][-1]
        r = PacketReader(last)
        self.assertEqual(r.read_varint(),eye.entity_id)
        self.assertEqual(tuple(r.read_double() for _ in range(6)),(eye.x,eye.y,eye.z,eye.vx,eye.vy,eye.vz))
        self.assertFalse(self.items.items)
        await self.throws.step()
        await c.barrier()
        self.assertFalse(self.throws._projectiles)
        self.assertEqual(self.items._reserved,0)
        drop, = self.items.items
        self.assertEqual(drop.position,(eye.x,eye.y,eye.z))
        self.assertEqual(drop.stack,stack.with_count(1))
        self.assertTrue(any(n=='entity_destroy' for n,_ in c.packets[start:]))
        self.assertTrue(any(b'entity.ender_eye.death' in b for _,b in c.packets[start:]))
        self.assertFalse(any(n=='world_event' for n,_ in c.packets[start:]))

    async def test_shatter_creative_native_event_without_drop(self):
        c,p = await self.connect()
        await p.set_game_mode(1)
        stack = self.inv.item('ender_eye')
        await self.inv.set_item(p,36,stack)
        self.throws.rng.randrange = lambda n: 0
        start = len(c.packets)
        await self.use(c)
        eye, = self.throws._projectiles.values()
        self.assertEqual(self.inv.inventories[p].slots[36],stack)
        self.assertEqual(self.items._reserved,0)
        for _ in range(81):
            await self.throws.step()
        await c.barrier()
        event, = [PacketReader(b) for n,b in c.packets[start:] if n=='world_event']
        self.assertEqual(event.read_int(),2003)
        self.assertEqual(read_position(event),tuple(map(math.floor,(eye.x,eye.y,eye.z))))
        self.assertEqual((event.read_int(),event.read_bool(),event.remaining()),(0,False,0))
        self.assertFalse(self.items.items)

    async def test_frame_hit_disabled_structures_and_capacity_never_consume(self):
        c,p = await self.connect()
        stack = self.inv.item('ender_eye',3)
        await self.inv.set_item(p,36,stack)
        self.world.generator.structures = False
        await self.use(c)
        self.world.generator.structures = True
        self.world.set_block(0,65,2,interaction_data().by_name['end_portal_frame'].default)
        await self.use(c)
        self.world.set_block(0,65,2,0)
        with self.items.reserve(self.world,((stack,p.position,(0.,0.,0.)),)):
            await self.use(c)
        self.assertFalse(self.throws._projectiles)
        self.assertEqual(self.inv.inventories[p].held,stack)
        await self.use(c)
        await self.use(c)
        self.assertEqual(self.inv.inventories[p].held,stack.with_count(2))
        self.assertEqual(self.stats.value(p,'used','ender_eye'),1)
        self.assertEqual(len(self.throws._projectiles),1)
        await self.handle.aclose()
        self.assertFalse(self.throws._projectiles)
        self.assertEqual(self.items._reserved,0)

    async def test_automatic_worker_goes_idle(self):
        c,p = await self.connect()
        self.throws.auto_tick = True
        await self.inv.set_item(p,36,self.inv.item('ender_eye'))
        self.assertIsNone(self.throws._worker)
        await self.use(c)
        eye, = self.throws._projectiles.values()
        worker = self.throws._worker
        self.assertIsNotNone(worker)
        eye.age = 80
        await asyncio.wait_for(asyncio.shield(worker),2)
        self.assertIsNone(self.throws._worker)
        self.assertFalse(self.throws._projectiles)
        self.assertEqual(self.items._reserved,0)

    async def test_transfer_removes_viewer_and_unloading_releases_drop(self):
        c,p = await self.connect()
        await self.inv.set_item(p,36,self.inv.item('ender_eye'))
        await self.use(c)
        eye, = self.throws._projectiles.values()
        self.assertIn(p,eye.viewers)
        other = self.server.create_instance('other',PlatformGenerator(radius=32))
        start = len(c.packets)
        self.assertTrue(p.transfer(other))
        await c.until('respawn',start=start)
        await c.load()
        await c.barrier()
        self.assertNotIn(p,eye.viewers)
        start = len(c.packets)
        for _ in range(8):
            await self.throws.step()
        await c.barrier()
        self.assertFalse(any(n in ('spawn_entity','sync_entity_position') for n,_ in c.packets[start:]))
        self.server.default_instance = other
        self.server.remove_instance(self.world)
        self.assertFalse(self.throws._projectiles)
        self.assertEqual(self.items._reserved,0)


class StrongholdPortalTCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_natural_frames_accept_eyes_and_transfer_to_end(self):
        server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.addAsyncCleanup(server.shutdown)
        g = LandscapeGenerator(seed=42)
        _,x,y,z = structures.nearest_structure(g,0,0,'stronghold')
        square = EndPortalSquare((x,y,z))
        world = server.create_instance('home',g,game_mode=1,spawn=(x+.5,y+1.,z-1.5))
        server.default_instance = world
        end = end_world(server)
        inv = PlayerInventoryModule(creative_starter=False)
        vitals = VitalsModule()
        throws = ThrowablesModule(inv,vitals,auto_tick=False)
        portals = EndPortalModule(world,end)
        for mod in (inv,vitals,CreativeModule(inventory=inv),throws,portals):
            server.install(mod)
        server.events.on(CommandEvent,lambda e:e.player.send_message('barrier'))
        port = (await server.start()).sockets[0].getsockname()[1]
        c = await RecordingClient.open(port)
        self.addAsyncCleanup(c.close)
        await c.configure('Explorer')
        await c.load()
        await c.barrier()
        player, = world.players
        await inv.set_item(player,36,inv.item('ender_eye'))
        needed = [pos for pos,face in square.frame() if world.get_block(*pos) == portals.geometry.frames[face][0]]
        self.assertGreater(len(needed),0)
        start = len(c.packets)
        for seq,pos in enumerate(needed,1):
            w = PacketWriter().write_varint(0)
            write_position(w,pos)
            w.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
            await c.send(UseItemOn.ID,w.write_bool(False).write_bool(False).write_varint(seq).getvalue())
        await c.barrier()
        frames = c.packets[start:]
        self.assertEqual([PacketReader(b).read_varint() for n,b in frames if n=='acknowledge_player_digging'],
                         list(range(1,len(needed)+1)))
        self.assertFalse(throws._projectiles)
        self.assertTrue(all(world.get_block(*cell) == portals.geometry.portal for cell in square.interior()))
        self.assertTrue(any(n=='world_event' and PacketReader(b).read_int()==1038 for n,b in frames))
        start = len(c.packets)
        w = PacketWriter().write_double(x+.5).write_double(float(y)).write_double(z+.5)
        await c.send(SetPlayerPositionAndRotation.ID,w.write_float(0.).write_float(0.).write_ubyte(1).getvalue())
        packet = PacketReader(await c.until('respawn',start=start))
        self.assertEqual((packet.read_varint(),packet.read_string()),(end.encoder.dimension_type_id,end.level_name))
        await c.load(sections=end.encoder.section_count)
        await c.barrier()
        self.assertIs(player.instance,end)
        self.assertEqual(player.position,END_ARRIVAL)
