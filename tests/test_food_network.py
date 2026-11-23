import asyncio
import time
import unittest

from mcserver import Server,ServerConfig,PlatformGenerator,CommandEvent
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.food import FoodModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import UseItem,PlayerDigging,write_position
from test_survival import Clock
from test_visibility import RecordingClient
from test_vitals import metadata


def effect(body):
    reader=PacketReader(body)
    result=tuple(reader.read_varint() for _ in range(4))+(reader.read_ubyte(),)
    if reader.remaining():raise AssertionError('effect tail')
    return result


class FoodNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.server.default_instance=self.world;self.clock=Clock();self.clients=[]
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(self.effects)
        self.meta=MetabolismModule(self.vitals,effects=self.effects,auto_tick=False);self.server.install(self.meta)
        self.food=FoodModule(self.inventory,self.vitals,effects=self.effects,auto_tick=False);self.server.install(self.food)
        self.server.install(PlayerVisibilityModule(equipment=self.inventory.equipment,health=self.vitals.status,extra_packets=self.food.entity_packets))
        self.server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1]
        self.client,self.player=await self.join('Actor')
    async def asyncTearDown(self):
        for client in self.clients:await client.close()
        await self.server.shutdown()
    async def join(self,name):
        client=await RecordingClient.open(self.port);self.clients.append(client)
        await client.configure(name);await client.load();await client.barrier()
        return client,next(player for player in self.world.players if player.username==name)
    async def use(self,hand=0,sequence=1):
        body=PacketWriter().write_varint(hand).write_varint(sequence).write_float(0.).write_float(0.).getvalue()
        await self.client.send(UseItem.ID,body);await self.client.barrier()
    async def finish(self,seconds=1.601):
        self.clock.advance(seconds);await self.food.queue.step();await self.client.barrier()
    async def test_tcp_offhand_release_then_finish_has_native_prediction_correction(self):
        await self.vitals.set_food(self.player,10,0.)
        await self.inventory.set_item(self.player,45,self.inventory.item('apple',3))
        await self.use(1);self.clock.advance(.7)
        writer=PacketWriter().write_varint(5);write_position(writer,(0,0,0));writer.write_byte(0).write_varint(2)
        await self.client.send(PlayerDigging.ID,writer.getvalue());await self.client.barrier()
        self.assertNotIn(self.player,self.food._uses)
        await self.finish();self.assertEqual(self.inventory.inventories[self.player].slots[45].count,3)
        start=len(self.client.packets);await self.use(1,3);await self.finish()
        self.assertEqual(self.vitals.get(self.player).food,14)
        packets=self.client.packets[start:]
        states=[metadata(body)[1].get(8) for name,body in packets if name=='entity_metadata']
        self.assertIn(3,states);self.assertIn(0,states)
        native=[body for name,body in packets if name=='set_player_inventory']
        reader=PacketReader(native[-1]);self.assertEqual(reader.read_varint(),40)
        self.assertEqual((reader.read_varint(),reader.read_varint()),(2,self.inventory.data.item_id('apple')))
        self.assertEqual((reader.read_varint(),reader.read_varint(),reader.remaining()),(0,0,0))
        self.assertTrue(any(name=='entity_status' and body[-1]==9 for name,body in packets))
    async def test_tcp_late_viewer_gets_active_hand_effects_and_absorption(self):
        await self.vitals.set_food(self.player,10,0.)
        await self.effects.apply(self.player,'night_vision',0,600)
        await self.effects.apply(self.player,'absorption',0,600)
        await self.inventory.set_item(self.player,45,self.inventory.item('apple',2));await self.use(1)
        viewer,other=await self.join('Viewer')
        values=[metadata(body) for name,body in viewer.packets if name=='entity_metadata']
        self.assertTrue(any(identity==self.player.entity_id and entries.get(8)==3 for identity,entries in values))
        self.assertTrue(any(identity==self.player.entity_id and entries.get(17)==4. for identity,entries in values))
        active=[effect(body) for name,body in viewer.packets if name=='entity_effect']
        self.assertTrue(any(row[:2]==(self.player.entity_id,15) for row in active))
        start=len(viewer.packets);await self.finish();await viewer.barrier()
        self.assertTrue(any(metadata(body)==(self.player.entity_id,{8:0}) for name,body in viewer.packets[start:] if name=='entity_metadata'))
    async def test_tcp_golden_apple_milk_and_native_effect_removal(self):
        await self.inventory.set_item(self.player,36,self.inventory.item('golden_apple'))
        await self.use();await self.finish()
        self.assertEqual(self.vitals.get(self.player).absorption,4.)
        active=[effect(body) for name,body in self.client.packets if name=='entity_effect']
        self.assertIn((self.player.entity_id,9,1,100,6),active)
        self.assertIn((self.player.entity_id,21,0,2400,6),active)
        await self.inventory.set_item(self.player,36,self.inventory.item('milk_bucket'))
        start=len(self.client.packets);await self.use(sequence=2);await self.finish()
        self.assertEqual(self.inventory.inventories[self.player].held,self.inventory.item('bucket'))
        removed=[]
        for name,body in self.client.packets[start:]:
            if name=='remove_entity_effect':
                reader=PacketReader(body);self.assertEqual(reader.read_varint(),self.player.entity_id)
                removed.append(reader.read_varint());self.assertFalse(reader.remaining())
        self.assertEqual(set(removed),{9,21});self.assertEqual(self.vitals.get(self.player).absorption,0.)


class AutomaticFoodNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_automatic_completion_waits_native_kelp_duration_then_worker_stops(self):
        server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2));client=None
        world=server.create_instance('world',PlatformGenerator(radius=32),game_mode=0);server.default_instance=world
        inventory=PlayerInventoryModule();server.install(inventory);vitals=VitalsModule();server.install(vitals)
        food=FoodModule(inventory,vitals);server.install(food)
        server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        listener=await server.start()
        try:
            client=await RecordingClient.open(listener.sockets[0].getsockname()[1]);await client.configure('Player')
            await client.load();await client.barrier();player=next(iter(world.players))
            await vitals.set_food(player,10,0.);await inventory.set_item(player,36,inventory.item('dried_kelp',2))
            start=len(client.packets);began=time.monotonic()
            writer=PacketWriter().write_varint(0).write_varint(1).write_float(0.).write_float(0.)
            await client.send(UseItem.ID,writer.getvalue());await client.barrier()
            self.assertEqual(inventory.inventories[player].held.count,2)
            await client.until('entity_status',lambda body:body[-1]==9,start)
            self.assertGreaterEqual(time.monotonic()-began,.77)
            await client.barrier();self.assertEqual(inventory.inventories[player].held.count,1)
            self.assertEqual(vitals.get(player).food,11)
            await asyncio.sleep(.01);self.assertIsNone(food.queue.worker);self.assertFalse(food.queue.slots)
        finally:
            if client is not None:await client.close()
            await server.shutdown()
