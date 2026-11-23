import asyncio
import random
import unittest
from unittest.mock import patch

from mcserver import Server,ServerConfig,PlatformGenerator,CommandEvent,PlayerLoginEvent
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.experience import ExperienceModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import ContainerClick
from test_survival import Clock
from test_visibility import RecordingClient
from test_items import spawn


def orb_metadata(body):
    r=PacketReader(body);identity=r.read_varint();entries={}
    while True:
        key=r.read_ubyte()
        if key==255:break
        kind=r.read_varint()
        if kind==1:value=r.read_varint()
        elif kind==8:value=r.read_bool()
        else:raise AssertionError('unexpected XP metadata kind')
        entries[key]=(kind,value)
    if r.remaining():raise AssertionError('XP metadata trailing bytes')
    return identity,entries

def experience(body):
    r=PacketReader(body);value=(r.read_float(),r.read_varint(),r.read_varint())
    if r.remaining():raise AssertionError('XP HUD trailing bytes')
    return value


class ExperienceNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2));self.clock=Clock()
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0);self.server.default_instance=self.world
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.xp=ExperienceModule(self.vitals,physics=False,auto_tick=False,clock=self.clock,rng=random.Random(3))
        self.xh=self.server.install(self.xp)
        self.processing=ProcessingModule(self.inventory,experience=self.xp,auto_tick=False,clock=self.clock);self.server.install(self.processing)
        self.server.events.on(CommandEvent,lambda e:e.player.send_message('barrier'))
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[]
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.server.shutdown();self.assertIsNone(self.server._listener);self.assertFalse(self.xp._items)
    async def client(self,name):
        c=await RecordingClient.open(self.port);self.clients.append(c)
        await c.configure(name);await c.load();await c.barrier()
        return c,next(p for world in self.server.instances.values() for p in world.players if p.username==name)
    async def test_tcp_generic_spawn_value_metadata_collect_remove_and_hud(self):
        a,p=await self.client('Collector');b,q=await self.client('Viewer');start=len(a.packets)
        orbs=await self.xp.award(self.world,7,p.position,velocity=(0.,0.,0.));orb=orbs[0]
        await a.barrier();await b.barrier()
        body=next(body for name,body in a.packets[start:] if name=='spawn_entity');entity=spawn(body)
        self.assertEqual((entity['type'],entity['position'],entity['data']),(49,p.position,0))
        metadata=next(body for name,body in a.packets[start:] if name=='entity_metadata')
        self.assertEqual(orb_metadata(metadata),(orb.entity_id,{8:(1,7),5:(8,True)}))
        start=len(a.packets);await self.xp.pickup(p,orb);await a.barrier();await b.barrier()
        names=[name for name,body in a.packets[start:]];self.assertLess(names.index('collect'),names.index('entity_destroy'))
        collect=next(body for name,body in a.packets[start:] if name=='collect');r=PacketReader(collect)
        self.assertEqual(tuple(r.read_varint() for _ in range(3)),(orb.entity_id,p.entity_id,1));self.assertFalse(r.remaining())
        values=[experience(body) for name,body in a.packets[start:] if name=='experience']
        self.assertEqual(values[-1],(0.,1,7));self.assertEqual(self.vitals.get(q).experience,0)
    async def test_tcp_furnace_payout_spawns_orbs_before_collection_changes_xp(self):
        c,p=await self.client('Forge');machine=self.processing.create()
        await self.processing.set_item(machine,0,self.inventory.item('raw_iron',4))
        await self.processing.set_item(machine,1,self.inventory.item('coal'))
        self.clock.now=self.processing.origin+40.;await self.processing.queue.step();await self.processing.open(p,machine)
        s=self.processing._sessions[p];start=len(c.packets)
        body=PacketWriter().write_varint(s.window).write_varint(s.state).write_short(2).write_byte(1).write_varint(0).write_varint(0).write_bool(False)
        with patch.object(self.xp.rng,'getrandbits',return_value=0):
            await c.send(ContainerClick.ID,body.getvalue());await c.barrier()
        self.assertEqual(self.vitals.get(p).experience,0);self.assertEqual(sum(o.value*o.count for o in self.xp.orbs),3)
        self.assertFalse(machine.used_recipes)
        self.assertTrue(any(name=='spawn_entity' and spawn(body)['type']==49 for name,body in c.packets[start:]))
        await self.xp.tick();await c.barrier();self.assertEqual(self.vitals.get(p).experience,3)
        self.assertEqual([experience(body)[2] for name,body in c.packets[start:] if name=='experience'][-1],3)
    async def test_tcp_instance_isolation_and_uninstall_remove_possible_entities(self):
        other=self.server.create_instance('other',PlatformGenerator(radius=32))
        self.server.events.on(PlayerLoginEvent,lambda e:setattr(e,'instance',other) if e.player.username=='Other' else None)
        a,p=await self.client('World');b,q=await self.client('Other');start_b=len(b.packets)
        await self.xp.award(self.world,7,(4.,64.,.5),velocity=(0.,0.,0.));await a.barrier();await b.barrier()
        self.assertFalse(any(name=='spawn_entity' for name,body in b.packets[start_b:]))
        start=len(a.packets);await self.xh.aclose();await a.barrier()
        self.assertIn('entity_destroy',[name for name,body in a.packets[start:]]);self.assertFalse(self.xp._viewers)
