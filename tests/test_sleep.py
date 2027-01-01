import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from mcserver import CommandEvent, PlatformGenerator, PlayerBedUseEvent, PlayerLoginEvent, PlayerRespawnEvent, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.sleep import SleepModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.nbt import translated_component
from mcserver.protocol.packets.entities import EntityAnimation, EntityMetadata
from mcserver.protocol.packets.gameplay import PlayerAction, UseItemOn, read_position, write_position
from mcserver.protocol.packets.play import GameEvent, SetPlayerPosition
from mcserver.protocol.packets.vitals import ActionBarText, ClientCommand
from mcserver.world.sleep import look_at_bed, sleep_rules, sleepers_needed
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent/'data/sleep_native.json').read_bytes())


def bed_states(facing='south'):
    red = interaction_data().by_name['red_bed']
    return (red.state(facing=facing,part='head',occupied=False),
            red.state(facing=facing,part='foot',occupied=False))


class Room:
    def __init__(self):
        self.cells = {}
        self.encoder = SimpleNamespace(min_y=-64,height=384)

    def get_block(self,x,y,z):
        return self.cells.get((x,y,z),0)


class SleepRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = sleep_rules()
        cls.native = NATIVE

    def test_native_spawn_clear_metadata_animation_and_action_bar_bytes(self):
        packets = {
            'sleeping':EntityMetadata(301,((6,20,2),(14,11,(-1,64,16)))),
            'standing':EntityMetadata(301,((6,20,0),(14,11,None))),
            'wake_hex':EntityAnimation(301,2),
            'missing_hex':GameEvent(0,0.),
            'bar_hex':ActionBarText(translated_component('block.minecraft.bed.no_sleep')),
        }
        for key,packet in packets.items():
            writer = PacketWriter();packet.write(writer)
            self.assertEqual(writer.getvalue().hex(),self.native[key],key)
        self.assertEqual((ActionBarText.ID,EntityAnimation.ID,EntityMetadata.ID,GameEvent.ID,PlayerAction.ID),
                         (0x57,0x02,0x63,0x26,0x2a))
        self.assertEqual(PlayerAction.STOP_SLEEPING,0)

    def test_all_native_wake_and_respawn_geometry_cases(self):
        directions = {'north':(0,-1),'east':(1,0),'south':(0,1),'west':(-1,0)}
        stone = interaction_data().by_name['stone'].default
        for facing,yaw,layout,expected in self.native['stand_cases']:
            with self.subTest(facing=facing,yaw=yaw,layout=layout):
                room = Room()
                head = (-1,64,16)
                dx,dz = directions[facing]
                foot = (-1-dx,64,16-dz)
                room.cells[head],room.cells[foot] = bed_states(facing)
                if layout<3:
                    room.cells.update({(x,63,z):stone for x in range(-3,2) for z in range(14,19)})
                if layout==1:
                    room.cells[-1-dz,64,16+dx] = stone
                if layout==2:
                    room.cells[-1-dz,64,16+dx] = room.cells[-1+dz,64,16-dx] = stone
                bed = self.rules.bed_at(room,foot)
                self.assertEqual(bed.head,head)
                found = self.rules.stand_up(room,bed,yaw)
                self.assertEqual(found,tuple(expected) if expected is not None else None)

    def test_native_quorum_and_exact_dark_boundaries(self):
        for players,percent,needed in self.native['quorum']:
            self.assertEqual(sleepers_needed(players,percent),needed)
        self.assertEqual([self.rules.dark(t) for t in (12522,12523,23477,23478)],
                         [False,True,True,False])
        self.assertTrue(self.rules.dark(12523-24000))
        self.assertEqual([self.rules.next_dawn(t) for t in (-200,18000,24000,42000)], [0,24000,48000,48000])


def appearance(client,player,start=0):
    result = []
    for name,body in client.packets[start:]:
        if name!='entity_metadata':
            continue
        reader = PacketReader(body)
        if reader.read_varint()!=player.entity_id:
            continue
        pose = -1;location = '-'
        while (key:=reader.read_ubyte())!=255:
            kind = reader.read_varint()
            if kind==0:
                reader.read_ubyte()
            elif kind in (1,20,42):
                value = reader.read_varint()
                if key==6:
                    pose = value
            elif kind==3:
                reader.read_float()
            elif kind==11:
                assert key==14
                location = read_position(reader) if reader.read_bool() else None
            else:
                raise AssertionError((key,kind))
        assert not reader.remaining()
        if location!='-':
            result.append((pose,location))
    return result


class SleepTCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_sleep_clears_configured_storm(self):
        from mcserver.modules.weather import WeatherModule
        from mcserver.world.weather import CLEAR_WEATHER

        self.world.time_of_day = 18000
        weather = WeatherModule(auto=False, clock=self.clock)
        self.server.install(weather)
        await weather.set_weather(self.world, 'thunder', immediate=True)
        client, player = await self.connect()
        await self.click(client)
        await self.confirm(client, player)
        self.assertIsNotNone(self.sleep.sleeping_at(player))
        self.clock.advance(5.01)
        self.assertEqual(await self.sleep.tick(), 1)
        self.clock.advance(5.2)
        self.assertEqual(await weather.step(), 1)
        await client.barrier()
        self.assertEqual(weather.snapshot(self.world), CLEAR_WEATHER)
        self.assertIn(('game_state_change', bytes.fromhex('0200000000')), client.packets)
        self.assertEqual(self.world.time_of_day, 24000)

    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.world = self.server.create_instance('beds',PlatformGenerator(radius=32),game_mode=0)
        self.side_world = self.server.create_instance('other',PlatformGenerator(radius=8),game_mode=0)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.inventory = PlayerInventoryModule(game_modes=(0,1,2));self.server.install(self.inventory)
        self.vitals = VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.visibility = PlayerVisibilityModule(equipment=self.inventory.equipment,health=self.vitals.status)
        self.server.install(self.visibility)
        self.entities = LivingEntitiesModule(auto_tick=False,clock=self.clock);self.server.install(self.entities)
        self.sleep = SleepModule(self.inventory,self.vitals,entities=self.entities,visibility=self.visibility,auto_tick=False)
        self.handle = self.server.install(self.sleep)
        self.world.set_blocks((*pos,state,False) for x in (1,3) for pos,state in zip(((x,64,2),(x,64,1)),bed_states()))
        self.head,self.foot = (1,64,2),(1,64,1)
        self.clients = []
        self.sequence = 0
        def login(event):
            if event.player.username=='Other':
                event.instance = self.side_world
            if event.player.username=='Spectator':
                event.game_mode = 3
            if event.player.username=='Bob':
                event.spawn = (3.5,64.,.5)
        self.server.events.on(PlayerLoginEvent,login)
        self.server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        self.listener = await self.server.start()
        self.port = self.listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.listener.is_serving() or self.server._tasks or self.sleep.queue.worker)
        self.assertFalse(self.sleep._spawn_points or self.sleep._sleepers or self.sleep._occupied or self.sleep.queue.slots)

    async def connect(self,name='Alice'):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name);await client.load();await client.barrier()
        player = next(p for w in self.server.instances.values() for p in w.players if p.username==name)
        return client,player

    async def click(self,client,position=None,hand=0):
        self.sequence += 1
        payload = PacketWriter().write_varint(hand)
        write_position(payload,self.foot if position is None else position)
        payload.write_varint(1).write_float(.5).write_float(.5625).write_float(.5)
        payload.write_bool(False).write_bool(False).write_varint(self.sequence)
        start = len(client.packets)
        await client.send(UseItemOn.ID,payload.getvalue());await client.barrier()
        self.assertIn(self.sequence,[PacketReader(body).read_varint() for name,body in client.packets[start:]
                                    if name=='acknowledge_player_digging'])
        return start

    async def confirm(self,client,player):
        pending, = player._handler._pending_teleports
        await client.send(0,PacketWriter().write_varint(pending).getvalue());await client.barrier()

    async def respawn(self,client,player,explicit=None):
        start = len(client.packets)
        self.assertTrue(await self.vitals.damage(player,1000.,bypass_immunity=True))
        if explicit is None:
            await client.send(ClientCommand.ID,PacketWriter().write_varint(0).getvalue())
        else:
            self.assertTrue(await self.vitals.respawn(player,explicit))
        await client.until('respawn',start=start)
        await client.load();await client.barrier()
        return client.packets[start:]

    async def test_daytime_saves_foot_click_and_uses_safe_bed_at_respawn(self):
        c,p = await self.connect()
        start = await self.click(c,hand=1)
        self.assertEqual(self.sleep.spawn_point(p).position,self.head)
        self.assertIsNone(self.sleep.sleeping_at(p))
        self.assertFalse(self.sleep.queue.slots)
        self.assertIn(('action_bar',bytes.fromhex(NATIVE['bar_hex'])),c.packets[start:])
        self.assertTrue(any(name=='system_chat' and b'block.minecraft.set_spawn' in body for name,body in c.packets[start:]))
        bed = self.sleep.rules.bed_at(self.world,self.head)
        expected = self.sleep.rules.stand_up(self.world,bed,0.)
        frames = await self.respawn(c,p)
        self.assertEqual(p.position,expected)
        self.assertEqual(p.rotation,look_at_bed(bed.head,expected))
        self.assertFalse(any(n=='game_state_change' and b[0]==0 for n,b in frames))

    async def test_sleep_and_wake_packets_and_late_viewer(self):
        self.world.time_of_day=18000
        c,p = await self.connect()
        await self.click(c)
        await self.confirm(c,p)
        self.assertEqual(self.sleep.sleeping_at(p),self.head)
        self.assertTrue(self.sleep.rules.bed_at(self.world,self.head).occupied)
        self.assertEqual(appearance(c,p)[-1],(2,self.head))
        peer,_ = await self.connect('Bob')
        remote,_ = await self.connect('Other')
        self.assertEqual(appearance(peer,p)[-1],(2,self.head))
        self.assertFalse(appearance(remote,p))
        prior = p.position
        payload = PacketWriter().write_double(4.5).write_double(64.).write_double(7.5).write_ubyte(1)
        await c.send(SetPlayerPosition.ID,payload.getvalue());await c.barrier()
        self.assertEqual(p.position,prior)
        for entity in (p.entity_id+1,p.entity_id):
            wake = PacketWriter().write_varint(entity).write_varint(0).write_varint(0)
            await c.send(PlayerAction.ID,wake.getvalue());await c.barrier()
            if entity!=p.entity_id:
                self.assertEqual(self.sleep.sleeping_at(p),self.head)
        await peer.barrier()
        self.assertIsNone(self.sleep.sleeping_at(p))
        self.assertFalse(self.sleep.rules.bed_at(self.world,self.head).occupied)
        self.assertEqual(appearance(c,p)[-1],(0,None))
        self.assertEqual(appearance(peer,p)[-1],(0,None))
        animation = PacketWriter();EntityAnimation(p.entity_id,2).write(animation)
        self.assertIn(('animation',animation.getvalue()),c.packets)
        self.assertIn(('animation',animation.getvalue()),peer.packets)
        self.assertFalse(self.sleep.queue.slots)

    async def test_cat_gift_capacity_does_not_interrupt_other_wakes(self):
        from mcserver.modules.items import ItemEntitiesModule
        from mcserver.modules.taming import TamingModule
        items = ItemEntitiesModule(self.inventory, max_items=0, auto_tick=False, clock=self.clock)
        self.server.install(items)
        rng = SimpleNamespace(random=lambda: 0., randrange=lambda n: n-1)
        taming = TamingModule(self.inventory, self.entities, items=items, rng=rng, auto_tick=False)
        self.server.install(taming)
        self.world.time_of_day = 18000
        a, p = await self.connect()
        b, q = await self.connect('Bob')
        cat = self.entities.create(self.world, 'cat', (2.5, 64., .5))
        taming._register_pet(cat, p, 'cat')
        await self.click(a)
        await self.click(b, (3,64,1))
        self.clock.advance(5.1)
        await self.sleep.tick()
        await a.barrier()
        await b.barrier()
        self.assertIsNone(self.sleep.queue.error)
        self.assertIsNone(self.sleep.sleeping_at(q))
        self.assertFalse(items.items or items.reserved_count)
        items.max_items = 1
        await taming.on_player_wake_dawn(p)
        gift, = items.items
        self.assertEqual(gift.stack, self.inventory.item('phantom_membrane'))

    async def test_quorum_skips_one_world_and_wakes_all(self):
        self.world.time_of_day=18000
        a,p = await self.connect()
        b,q = await self.connect('Bob')
        await self.connect('Spectator')
        await self.connect('Other')
        await self.click(a)
        self.clock.advance(10.)
        self.assertFalse(self.sleep.queue.slots)
        self.assertIsNotNone(self.sleep.sleeping_at(p))
        await self.click(b,(3,64,1))
        self.assertIn(self.world,self.sleep.queue.slots)
        self.clock.advance(4.99)
        self.assertEqual(await self.sleep.tick(),0)
        self.clock.advance(.02)
        self.assertEqual(await self.sleep.tick(),1)
        await a.barrier();await b.barrier()
        self.assertEqual((self.world.time_of_day,self.side_world.time_of_day),(24000,6000))
        self.assertIsNone(self.sleep.sleeping_at(p));self.assertIsNone(self.sleep.sleeping_at(q))
        self.assertTrue(any(name=='update_time' for name,_ in a.packets))
        self.assertFalse(self.sleep.queue.slots or self.sleep.queue.error)

    async def test_obstruction_and_nearby_monster_are_distinct(self):
        self.world.time_of_day=18000
        c,p = await self.connect()
        stone = interaction_data().by_name['stone'].default
        self.world.set_block(1,65,2,stone)
        start = await self.click(c)
        self.assertTrue(any(name=='action_bar' and b'bed.obstructed' in body for name,body in c.packets[start:]))
        self.assertIsNone(self.sleep.spawn_point(p))
        self.world.set_block(1,65,2,0)
        mob = await self.entities.spawn(self.world,'zombie',(1.5,64.,7.5))
        start = await self.click(c)
        self.assertTrue(any(name=='action_bar' and b'bed.not_safe' in body for name,body in c.packets[start:]))
        self.assertIsNotNone(self.sleep.spawn_point(p));self.assertIsNone(self.sleep.sleeping_at(p))
        await self.entities.remove(mob)
        await self.click(c)
        self.assertEqual(self.sleep.sleeping_at(p),self.head)

    async def test_broken_bed_uses_default_and_sends_native_fallback_notice(self):
        c,p = await self.connect()
        await self.click(c)
        async def remove_bed(event):
            self.world.set_block(*self.head,0)
        off = self.server.events.on(PlayerRespawnEvent,remove_bed,priority=110)
        try:
            frames = await self.respawn(c,p)
        finally:
            off()
        self.assertEqual(p.position,p.spawn)
        self.assertIsNone(self.sleep.spawn_point(p))
        self.assertIn(('game_state_change',bytes.fromhex(NATIVE['missing_hex'])),frames)

    async def test_respawn_resolves_bed_again_after_old_chunk_ack(self):
        c,p = await self.connect()
        await self.click(c)
        start = len(c.packets)
        await p.teleport(80.5,64.,80.5)
        await c.until('chunk_batch_finished',start=start)
        before = len(c.packets)
        self.assertTrue(await self.vitals.damage(p,1000.,bypass_immunity=True))
        await c.send(ClientCommand.ID,PacketWriter().write_varint(0).getvalue())
        await c.barrier()
        self.assertTrue(p._handler._chunk_reload and p._handler._awaiting_batch)
        self.assertFalse(any(n=='respawn' for n,_ in c.packets[before:]))
        self.world.set_block(*self.head,0)
        await c.ack()
        await c.until('respawn',start=before)
        await c.load();await c.barrier()
        self.assertEqual(p.position,p.spawn)
        self.assertIn(('game_state_change',bytes.fromhex(NATIVE['missing_hex'])),c.packets[before:])

    async def test_damage_wakes_and_same_uuid_keeps_spawn_after_reconnect(self):
        self.world.time_of_day=18000
        c,p = await self.connect()
        await self.click(c)
        self.assertTrue(await self.vitals.damage(p,1.,bypass_immunity=True))
        self.assertIsNone(self.sleep.sleeping_at(p))
        saved = self.sleep.spawn_point(p)
        await c.close();await p.connection.close()
        d,q = await self.connect()
        self.assertEqual(self.sleep.spawn_point(q),saved)
        await self.respawn(d,q)
        self.assertNotEqual(q.position,q.spawn)

    async def test_raw_edit_wakes_without_recreating_a_removed_half(self):
        self.world.time_of_day=18000
        c,p = await self.connect()
        await self.click(c)
        self.world.set_block(*self.head,0)
        self.assertEqual(await self.sleep.tick(),1)
        await c.barrier()
        self.assertEqual(self.world.get_block(*self.head),0)
        self.assertEqual(self.world.get_block(*self.foot),bed_states()[1])
        self.assertIsNone(self.sleep.sleeping_at(p))
        self.assertFalse(self.sleep.queue.slots or self.sleep.queue.error)

    async def test_veto_and_explicit_spawn_are_respected(self):
        self.world.time_of_day=18000
        c,p = await self.connect()
        off = self.server.events.on(PlayerBedUseEvent,lambda event:setattr(event,'cancelled',True))
        try:
            await self.click(c)
        finally:
            off()
        self.assertIsNone(self.sleep.sleeping_at(p));self.assertIsNone(self.sleep.spawn_point(p))
        await self.click(c)
        point = (4.5,64.,4.5)
        await self.respawn(c,p,point)
        self.assertEqual(p.position,point)
        self.assertIsNotNone(self.sleep.spawn_point(p))
        self.assertFalse(self.sleep.rules.bed_at(self.world,self.head).occupied)

    async def test_application_teleport_and_close_release_sleep(self):
        self.world.time_of_day=18000
        c,p = await self.connect()
        await self.click(c)
        point = (4.5,64.,4.5)
        await p.teleport(*point)
        self.assertEqual(p.position,point)
        self.assertIsNone(self.sleep.sleeping_at(p))
        await p.teleport(.5,64.,.5)
        await self.confirm(c,p)
        await self.click(c)
        self.assertIsNotNone(self.sleep.sleeping_at(p))
        await self.handle.aclose()
        self.assertIsNone(self.sleep.sleeping_at(p))
        self.assertFalse(self.sleep.rules.bed_at(self.world,self.head).occupied)
        self.assertFalse(self.sleep._spawn_points or self.sleep.queue.slots)
        self.assertFalse(hasattr(self.server,'_sleep_service') or hasattr(self.server,'_block_commit_observers'))
