import asyncio
import unittest
from unittest.mock import patch

from mcserver import Server,ServerConfig,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent,ContainerClickEvent,CommandEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.crafting import CraftingModule
from mcserver.protocol.state import State
from mcserver.protocol.buffer import PacketWriter,PacketReader
from mcserver.protocol.packets.gameplay import SetPlayerInventorySlot,ContainerClick,ItemStack
from test_survival import Writer
from test_visibility import RecordingClient


class PlayerSlotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32))
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.containers=ContainerModule(self.inventory);self.server.install(self.containers)
        self.crafting=CraftingModule(self.inventory);self.server.install(self.crafting)
        self.connection=Connection(self.server,asyncio.StreamReader(),Writer());self.connection.set_state(State.PLAY)
        self.connection.username='Player';self.connection.uuid=offline_uuid('Player');self.connection.entity_id=self.server.next_entity_id()
        h=self.connection.play;h.instance=self.world;h.joined=True;h.x,h.y,h.z=.5,64.,.5
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.player=h.player;self.world.players.add(self.player);await self.server.events.emit(PlayerJoinEvent(self.player))
        self.inv=self.inventory.inventories[self.player]
    async def asyncTearDown(self):await self.server.shutdown()
    async def capture(self,operation):
        packets=[];original=Connection.send
        async def send(connection,packet):packets.append(packet);await original(connection,packet)
        with patch.object(Connection,'send',send):await operation()
        return [p for p in packets if isinstance(p,SetPlayerInventorySlot)]
    async def test_native_wire_and_window_zero_mapping(self):
        self.assertEqual(SetPlayerInventorySlot.ID,0x6c)
        w=PacketWriter();SetPlayerInventorySlot(40,ItemStack(1,3)).write(w)
        self.assertEqual(w.getvalue(),bytes.fromhex('2803010000'))
        w=PacketWriter();SetPlayerInventorySlot(0,None).write(w);self.assertEqual(w.getvalue(),b'\0\0')
        for slot,native in ((36,0),(44,8),(9,9),(35,35),(5,39),(6,38),(7,37),(8,36),(45,40)):
            packets=await self.capture(lambda:self.inventory.sync_player_slot(self.player,slot))
            self.assertEqual(packets[0].slot,native)
        for slot in (0,1,4,-1,46,True):
            with self.assertRaises(ValueError):await self.inventory.sync_player_slot(self.player,slot)
    async def test_stale_container_offhand_swap_is_corrected_independently_of_menu_slots(self):
        self.inv.slots[45]=self.inventory.item('apple',3)
        menu=self.containers.create(1);await self.containers.open(self.player,menu)
        owner,window=self.inventory.menu_token(self.player)
        packet=ContainerClick(window,0x7fffffff,0,40,2)
        packets=await self.capture(lambda:self.server.events.emit(PacketReceiveEvent(self.connection,packet)))
        self.assertEqual((packets[-1].slot,packets[-1].item),(40,self.inventory.item('apple',3)))
        self.assertIsNone(menu.get_item(0))
    async def test_accepted_and_cancelled_container_swaps_refresh_hidden_offhand(self):
        menu=self.containers.create(1);await self.containers.set_item(menu,0,self.inventory.item('stone',2))
        self.inv.slots[45]=self.inventory.item('apple',3);await self.containers.open(self.player,menu)
        session=self.containers._sessions[self.player]
        packet=ContainerClick(session.window,session.state,0,40,2)
        packets=await self.capture(lambda:self.server.events.emit(PacketReceiveEvent(self.connection,packet)))
        self.assertEqual(packets[-1].item,self.inventory.item('stone',2));self.assertEqual(menu.get_item(0),self.inventory.item('apple',3))
        remove=self.server.events.on(ContainerClickEvent,lambda e:setattr(e,'cancelled',True))
        packet=ContainerClick(session.window,session.state,0,40,2)
        packets=await self.capture(lambda:self.server.events.emit(PacketReceiveEvent(self.connection,packet)))
        self.assertEqual(packets[-1].item,self.inventory.item('stone',2));remove()
    async def test_stale_workbench_swap_and_api_updates_refresh_offhand(self):
        self.inv.slots[45]=self.inventory.item('apple',3);await self.crafting.open(self.player)
        owner,window=self.inventory.menu_token(self.player);packet=ContainerClick(window,0x7fffffff,1,40,2)
        packets=await self.capture(lambda:self.server.events.emit(PacketReceiveEvent(self.connection,packet)))
        self.assertEqual(packets[-1].item,self.inventory.item('apple',3))
        packets=await self.capture(lambda:self.inventory.set_item(self.player,45,self.inventory.item('bread',2)))
        self.assertEqual((packets[-1].slot,packets[-1].item),(40,self.inventory.item('bread',2)))


class PlayerSlotNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_rejected_f_swap_contains_native_offhand_refresh(self):
        server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        world=server.create_instance('world',PlatformGenerator(radius=32));server.default_instance=world
        inventory=PlayerInventoryModule();server.install(inventory);containers=ContainerModule(inventory);server.install(containers)
        server.events.on(CommandEvent,lambda e:e.player.send_message('barrier'))
        listener=await server.start();client=None
        try:
            client=await RecordingClient.open(listener.sockets[0].getsockname()[1]);await client.configure('Player')
            await client.load();await client.barrier();player=next(iter(world.players))
            await inventory.set_item(player,45,inventory.item('apple',3));menu=containers.create(1)
            await containers.open(player,menu);await client.barrier();start=len(client.packets)
            window=inventory.menu_token(player)[1]
            w=PacketWriter().write_varint(window).write_varint(0x7fffffff).write_short(0).write_byte(40).write_varint(2).write_varint(0).write_bool(False)
            await client.send(ContainerClick.ID,w.getvalue());await client.barrier()
            frames=[body for name,body in client.packets[start:] if name=='set_player_inventory']
            self.assertEqual(len(frames),1);r=PacketReader(frames[0]);self.assertEqual(r.read_varint(),40)
            self.assertEqual(r.read_varint(),3);self.assertEqual(r.read_varint(),inventory.data.item_id('apple'))
            self.assertEqual((r.read_varint(),r.read_varint(),r.remaining()),(0,0,0))
        finally:
            if client is not None:await client.close()
            await server.shutdown()
