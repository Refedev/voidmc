import asyncio
import json
from pathlib import Path
import unittest

from mcserver import BlockInteractEvent, CommandEvent, EndGenerator, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.containers import ContainerModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.end_portals import EndPortalModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.sleep import SleepModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import LevelEvent, UseItemOn, read_position, write_position
from mcserver.protocol.packets.play import ChatCommand, GameEvent, GAME_EVENT_WIN_GAME, SetPlayerPositionAndRotation
from mcserver.protocol.packets.signs import BlockEntityData
from mcserver.protocol.packets.vitals import ClientCommand
from mcserver.world.end import BIOMES
from mcserver.world.end_portal import END_ARRIVAL, EndPortalGeometry, EndPortalSquare, landing_cells
from test_sleep import bed_states
from test_visibility import RecordingClient, parse_spawn
from test_vitals import Clock, respawn


NATIVE = json.loads((Path(__file__).parent/'data/end-portals-native.json').read_bytes())
RETURN = (96,49,0)


def end_world(server,generator=None):
    return server.create_instance('end',generator,dimension='minecraft:the_end',biome='minecraft:the_end',spawn=END_ARRIVAL)


def native_packet(packet):
    writer = PacketWriter().write_varint(packet.ID)
    packet.write(writer)
    return writer.getvalue().hex()


class EndGeometryTests(unittest.TestCase):
    def test_native_ring_direction_shape_and_packet_examples(self):
        geometry = EndPortalGeometry()
        self.assertEqual({face:list(states) for face,states in geometry.frames.items()},NATIVE['frames'])
        self.assertEqual(geometry.portal,NATIVE['portal'])
        square = EndPortalSquare((15,64,-1))
        blocks = {cell:geometry.frames[face][1] for cell,face in square.frame()}
        clicked = (15,64,-3)
        self.assertEqual(geometry.completed(blocks.get,clicked,'south'),square)
        self.assertEqual(list(next(square.interior())),NATIVE['ring'][0])
        blocks[clicked] = geometry.frames['south'][0]
        self.assertEqual(geometry.completed(blocks.get,clicked,'south') is None,NATIVE['ring'][1])
        blocks[clicked] = geometry.frames['north'][1]
        self.assertEqual(geometry.completed(blocks.get,clicked,'south') is None,NATIVE['ring'][2])
        self.assertFalse(tuple(square.contacts((15.5,64.75,-.5))))
        self.assertTrue(tuple(square.contacts((15.5,64.74,-.5))))
        self.assertFalse(tuple(square.contacts((15.5,62.5,-.5))))
        cells = tuple(landing_cells())
        floor = [y for _,y,_,is_floor in cells if is_floor]
        self.assertEqual([len(floor),floor[0],len(cells)-len(floor)],NATIVE['landing_platform'])
        x,y,z = NATIVE['end_spawn']
        self.assertEqual(END_ARRIVAL,(x+.5,y-1.,z+.5))
        samples = {'eye': LevelEvent(1503,square.center,0),'open':LevelEvent(1038,square.center,0,True),
                   'credits':GameEvent(GAME_EVENT_WIN_GAME),
                   'entity':BlockEntityData(square.center,NATIVE['block_entity'],b'\x0a\x00')}
        self.assertEqual({key:native_packet(value) for key,value in samples.items()},NATIVE['packets'])
        self.assertEqual(ClientCommand.read(PacketReader(bytes((NATIVE['perform_respawn'],)))).action,0)

    def test_end_terrain_platform_outer_biomes_and_query_match_chunks(self):
        generator = EndGenerator()
        world = end_world(Server(),generator)
        encoder = world.encoder
        data = interaction_data().by_name
        for x,y,z,is_floor in landing_cells():
            self.assertEqual(world.get_block(x,y,z),data['obsidian'].default if is_floor else 0)
        self.assertEqual(generator.sea_level,0)
        self.assertFalse(world.generator.is_flat)
        ids = set()
        for cx,cz in ((0,0),(6,0),(10,0),(19,2),(20,2),(21,3),(14,14),(-20,-21)):
            chunk = generator.generate(cx,cz,encoder)
            ids.update(chunk.get_biome(x,64,z) for x in (2,6,10,14) for z in (2,6,10,14))
            for x in (0,1,7,14,15):
                for z in (0,2,8,13,15):
                    for y in range(30,109):
                        state = generator.get_block(cx*16+x,y,cz*16+z,encoder)
                        self.assertEqual(chunk.get_block(x,y,z),state)
        self.assertTrue(ids.issubset({encoder.biome_ids['minecraft:'+name] for name in BIOMES}))
        self.assertGreaterEqual(len(ids),4)
        outer = generator.generate(20,2,encoder)
        self.assertTrue(any(data['chorus_plant'].minimum<=v>>1<=data['chorus_plant'].maximum
                            for section in outer._sections.values() for v in section.palette))
        self.assertFalse(generator.generate(10,0,encoder)._sections)
        self.assertNotEqual(encoder.encode_chunk(EndGenerator(43).generate(0,0,encoder)),
                            encoder.encode_chunk(generator.generate(0,0,encoder)))

    def test_landing_path_reaches_the_seeded_shore_without_large_steps(self):
        for seed in (0,42,-31,31415,309):
            generator = EndGenerator(seed)
            heights = [generator._column(x,0)[1] for x in range(64,103)]
            self.assertEqual(heights[-1],48)
            self.assertTrue(all(abs(a-b)<=1 for a,b in zip(heights,heights[1:])),seed)


class EndPortalNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.world = self.server.create_instance('home',PlatformGenerator(radius=32),game_mode=0)
        self.end = end_world(self.server)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.vitals = VitalsModule(clock=self.clock)
        self.inventory = PlayerInventoryModule()
        self.items = ItemEntitiesModule(self.inventory,auto_tick=False,physics=False)
        self.sleep = SleepModule(self.inventory,self.vitals,auto_tick=False)
        self.portals = EndPortalModule(self.world,self.end,clock=self.clock)
        for module in (self.vitals,self.inventory,self.items,CreativeModule(inventory=self.inventory),
                       SurvivalModule(self.inventory,self.items,auto_tick=False),ContainerModule(self.inventory),
                       self.sleep):
            self.server.install(module)
        self.portal_handle = self.server.install(self.portals)
        self.server.events.on(PlayerLoginEvent,lambda event:setattr(event,'game_mode',1) if event.player.username.startswith('Creative') else None)

        async def command(event):
            if event.command=='barrier':
                await event.player.send_message('barrier')

        self.server.events.on(CommandEvent,command)
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self.server.shutdown)

    async def client(self,name='EndPlayer'):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await self.barrier(client)
        return client,next(p for p in self.world.players if p.username==name)

    async def until(self,client,criterion,start):
        for name,body in client.packets[start:]:
            if criterion(name,body):
                return body
        async with asyncio.timeout(5):
            while True:
                await client.recv()
                name,body = client.packets[-1]
                if name=='chunk_batch_finished':
                    await client.ack()
                if criterion(name,body):
                    return body

    async def barrier(self,client):
        start = len(client.packets)
        await client.send(ChatCommand.ID,PacketWriter().write_string('barrier').getvalue())
        await self.until(client,lambda n,b:n=='system_chat' and b'barrier' in b,start)

    async def move(self,client,position,pitch=0.):
        w = PacketWriter()
        for value in position:
            w.write_double(value)
        await client.send(SetPlayerPositionAndRotation.ID,w.write_float(18.).write_float(pitch).write_ubyte(1).getvalue())

    def frame(self,center=(3,64,0),*,missing=(1,64,0),wrong=None):
        square = EndPortalSquare(center)
        for cell,face in square.frame():
            state = self.portals.geometry.frames['north' if cell==wrong else face][int(cell!=missing)]
            self.world.set_block(*cell,state)
        return square

    async def use_eye(self,client,position=(1,64,0),sequence=1):
        w = PacketWriter().write_varint(0)
        write_position(w,position)
        w.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
        await client.send(UseItemOn.ID,w.write_bool(False).write_bool(False).write_varint(sequence).getvalue())
        await self.barrier(client)

    async def transfer_packet(self,client,world,start):
        packet = respawn(await self.until(client,lambda n,b:n=='respawn',start))
        await client.load(sections=world.encoder.section_count)
        await self.barrier(client)
        self.assertEqual(packet['dimension'],world.level_name)
        self.assertEqual(packet['cooldown'],10)
        return packet

    async def enter(self,client):
        start = len(client.packets)
        await self.move(client,(3.5,64.,.5),pitch=12.)
        record = await self.transfer_packet(client,self.end,start)
        self.assertEqual(record['sea'],0)
        await self.until(client,lambda n,b:n=='world_event' and PacketReader(b).read_int()==1032,start)

    async def test_survival_eye_and_portal_commit_with_native_live_records_and_loot(self):
        square = self.frame()
        wool = interaction_data().by_name['white_wool'].default
        self.world.set_block(3,64,0,wool)
        client,player = await self.client()
        await self.inventory.set_item(player,36,self.inventory.item('ender_eye',2))
        start = len(client.packets)
        await self.use_eye(client)
        self.assertEqual(self.inventory.inventories[player].held.count,1)
        self.assertTrue(all(self.world.get_block(*cell)==self.portals.geometry.portal for cell in square.interior()))
        records = set()
        effects = []
        for name,body in client.packets[start:]:
            r = PacketReader(body)
            if name=='tile_entity_data':
                records.add(read_position(r))
                self.assertEqual((r.read_varint(),r.read_rest()),(NATIVE['block_entity'],b'\x0a\x00'))
            elif name=='world_event':
                effects.append(r.read_int())
        self.assertEqual(records,set(square.interior()))
        self.assertEqual(effects[-2:],[1503,1038])
        self.assertTrue(any(actor.stack.item_id==self.inventory.item('white_wool').item_id
                            for actor in self.items.items))
        await self.use_eye(client,sequence=2)
        self.assertEqual(self.inventory.inventories[player].held.count,1)

    async def test_wrong_direction_and_cancelled_eye_leave_the_inside_empty(self):
        square = self.frame(wrong=(3,64,-2))
        client,player = await self.client('CreativeEnd')
        await self.inventory.set_item(player,36,self.inventory.item('ender_eye'))
        remove = self.server.events.on(BlockInteractEvent,lambda event:setattr(event,'cancelled',True))
        await self.use_eye(client)
        self.assertEqual(self.world.get_block(1,64,0),self.portals.geometry.frames['east'][0])
        remove()
        await self.use_eye(client,sequence=2)
        self.assertEqual(self.world.get_block(1,64,0),self.portals.geometry.frames['east'][1])
        self.assertEqual(self.inventory.inventories[player].held.count,1)
        self.assertTrue(all(self.world.get_block(*cell)==0 for cell in square.interior()))

    async def test_protected_block_entity_keeps_final_eye_available(self):
        square = self.frame()
        chest = interaction_data().by_name['chest'].default
        self.world.set_block(*square.center,chest)
        client,player = await self.client()
        await self.inventory.set_item(player,36,self.inventory.item('ender_eye'))
        await self.use_eye(client)
        self.assertEqual(self.world.get_block(*square.center),chest)
        self.assertEqual(self.world.get_block(1,64,0),self.portals.geometry.frames['east'][0])
        self.assertEqual(self.inventory.inventories[player].held.count,1)

    async def test_tcp_living_round_trip_replicates_same_identity_in_only_one_world(self):
        self.portal_handle.uninstall()
        entities = LivingEntitiesModule(clock=self.clock,auto_tick=False)
        self.server.install(entities)
        self.portals = EndPortalModule(self.world,self.end,entities=entities,clock=self.clock)
        self.server.install(self.portals)
        self.assertTrue(await self.portals.open_ring(self.frame(missing=None).center))
        self.assertTrue(await self.portals.open_exit(RETURN))
        home, local = await self.client('Home')
        away, remote = await self.client('Away')
        await self.enter(away)
        pig = await entities.spawn(self.world,'pig',(.5,64.,2.5),baby=True)
        await self.barrier(home)
        self.assertTrue(entities.visible_to(local,pig))
        self.assertFalse(entities.visible_to(remote,pig))

        async def cross(source,target,location,point):
            before,after = len(source.packets),len(target.packets)
            await entities.move(pig,location)
            await self.barrier(source)
            await self.barrier(target)
            removes = [PacketReader(b) for n,b in source.packets[before:] if n=='entity_destroy']
            self.assertEqual([(r.read_varint(),r.read_varint()) for r in removes],[(1,pig.entity_id)])
            spawns = [parse_spawn(b) for n,b in target.packets[after:] if n=='spawn_entity']
            self.assertEqual([(s['id'],s['uuid'],s['position']) for s in spawns],
                             [(pig.entity_id,pig.uuid,point)])
            self.assertFalse(any(n=='respawn' for n,_ in target.packets[after:]))

        await cross(home,away,(3.5,64.,.5),END_ARRIVAL)
        self.assertTrue(entities.visible_to(remote,pig))
        self.assertFalse(entities.visible_to(local,pig))
        self.clock.advance(16.)
        await cross(away,home,(96.5,49.,.5),self.world.spawn)
        self.assertTrue(entities.visible_to(local,pig))
        self.assertFalse(entities.visible_to(remote,pig))
        self.assertFalse(self.portals._credits)

    async def test_first_return_credits_then_bed_and_second_return_reuses_transfer(self):
        square = self.frame(missing=None)
        self.assertTrue(await self.portals.open_ring(square.center))
        self.assertTrue(await self.portals.open_exit(RETURN))
        foot,head = (2,64,3),(2,64,4)
        top,bottom = bed_states()
        self.world.set_block(*foot,bottom)
        self.world.set_block(*head,top)
        client,player = await self.client()
        await self.inventory.set_item(player,39,self.inventory.item('diamond',3))
        self.assertTrue(await self.sleep.use(player,foot))
        bed_point,bed_turn = self.sleep.resolve_bed_spawn(player,self.world)
        await self.enter(client)
        self.assertEqual((player.position,player.rotation),(END_ARRIVAL,(90.,12.)))
        self.assertTrue(all(self.end.get_block(x,y,z)==self.portals.geometry.obsidian
                            for x,y,z,is_floor in landing_cells() if is_floor))
        self.clock.advance(1.)
        start = len(client.packets)
        await self.move(client,(96.5,49.,.5))
        payload = await self.until(client,lambda n,b:n=='game_state_change' and b==bytes.fromhex(NATIVE['packets']['credits'])[1:],start)
        self.assertEqual(payload,bytes((4,0,0,0,0)))
        self.assertIs(player.instance,self.end)
        self.assertFalse(player.can_interact)
        await client.send(ClientCommand.ID,b'\0')
        await self.transfer_packet(client,self.world,start)
        self.assertEqual(player.position,bed_point)
        self.assertAlmostEqual(player.rotation[0],bed_turn[0],places=4)
        self.assertEqual(self.inventory.inventories[player].slots[39].count,3)
        self.clock.advance(1.)
        await self.enter(client)
        self.clock.advance(1.)
        start = len(client.packets)
        await self.move(client,(96.5,49.,.5))
        await self.transfer_packet(client,self.world,start)
        self.assertFalse(any(n=='game_state_change' and b[:1]==b'\x04' for n,b in client.packets[start:]))

    async def test_obstructed_platform_prevents_transfer_without_removing_blocks(self):
        square = self.frame(missing=None)
        self.assertTrue(await self.portals.open_ring(square.center))
        stone = interaction_data().by_name['stone'].default
        self.end.set_block(100,50,0,stone)
        client,player = await self.client()
        start = len(client.packets)
        await self.move(client,(3.5,64.,.5))
        await self.barrier(client)
        self.assertIs(player.instance,self.world)
        self.assertEqual(self.end.get_block(100,50,0),stone)
        self.assertFalse(any(n=='respawn' for n,_ in client.packets[start:]))
        self.assertTrue(player.can_interact)

    async def test_platform_edit_during_old_batch_ack_aborts_pending_arrival(self):
        square = self.frame(center=(18,64,0),missing=None)
        self.assertTrue(await self.portals.open_ring(square.center))
        client,player = await self.client()
        await self.move(client,(16.5,64.,.5))
        async with asyncio.timeout(5):
            while True:
                await client.recv()
                if client.packets[-1][0]=='chunk_batch_finished':
                    break
        start = len(client.packets)
        await self.move(client,(18.5,64.,.5))
        await self.barrier(client)
        self.assertIsNotNone(player._handler._transfer_task)
        stone = interaction_data().by_name['stone'].default
        self.end.set_block(100,50,0,stone)
        await client.ack()
        await client.load()
        await self.barrier(client)
        self.assertIs(player.instance,self.world)
        self.assertTrue(player.has_chunk(1,0))
        self.assertTrue(player.can_interact)
        self.assertFalse(any(name=='respawn' for name,_ in client.packets[start:]))
        self.assertEqual(self.end.get_block(100,50,0),stone)

    async def test_late_join_gets_portal_render_records_from_both_chunks(self):
        square = self.frame(missing=None)
        self.assertTrue(await self.portals.open_ring(square.center))
        client,_ = await self.client()
        found = set()
        for name,body in client.packets:
            if name!='map_chunk':
                continue
            reader = PacketReader(body)
            cx,cz = reader.read_int(),reader.read_int()
            for _ in range(reader.read_varint()):
                reader.read_varint()
                reader.read_bytes(reader.read_varint()*8)
            reader.read_byte_array()
            for _ in range(reader.read_varint()):
                packed,y = reader.read_ubyte(),reader.read_short()
                self.assertEqual((reader.read_varint(),reader.read_ubyte()),(NATIVE['block_entity'],0))
                found.add((cx*16+(packed>>4),y,cz*16+(packed&15)))
        self.assertEqual(found,set(square.interior()))
