"""Socket tests: target wire layouts are read independently from encoders."""
import unittest

from mcserver import Server,ServerConfig,PlatformGenerator,CommandEvent
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.processing import ProcessingModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import ContainerClick,UseItemOn,write_position
from mcserver.protocol.packets.crafting import CraftRecipeRequest
from processing_wire import Reader
from test_containers import contents
from test_survival import Clock
from test_visibility import RecordingClient
from tools.fake_client import skip_network_nbt


class ProcessingNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.server.default_instance=self.world;self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.crafting=CraftingModule(self.inventory);self.ch=self.server.install(self.crafting)
        self.clock=Clock();self.processing=ProcessingModule(self.inventory,auto_tick=False,clock=self.clock)
        self.ph=self.server.install(self.processing);self.clients=[]
        async def barrier(event):await event.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1]
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.server.shutdown();self.assertFalse(self.processing.queue.pending)
        self.assertFalse(self.processing._sessions);self.assertIsNone(self.server._listener)
    async def client(self,name):
        c=await RecordingClient.open(self.port);self.clients.append(c)
        await c.configure(name);await c.load();await c.barrier()
        return c,next(p for p in self.world.players if p.username==name)
    def item(self,name,count=1):return self.inventory.item(name,count)
    async def tick(self,value):
        self.clock.now=self.processing.origin+value*.05;await self.processing.queue.step()
        self.assertIsNone(self.processing.queue.error)
    async def click(self,c,p,slot,mode=0,window=None,state=None):
        s=self.processing._sessions[p]
        w=PacketWriter().write_varint(s.window if window is None else window).write_varint(s.state if state is None else state)
        w.write_short(slot).write_byte(0).write_varint(mode).write_varint(0).write_bool(False)
        await c.send(ContainerClick.ID,w.getvalue());await c.barrier()
    async def open(self,c,p,machine):
        start=len(c.packets);self.assertTrue(await self.processing.open(p,machine));await c.barrier()
        body=next(body for name,body in c.packets[start:] if name=='open_window');r=PacketReader(body)
        window,menu=r.read_varint(),r.read_varint();skip_network_nbt(r);self.assertFalse(r.remaining())
        self.assertEqual(menu,self.processing._menu_id(machine))
        payload=next(body for name,body in c.packets[start:] if name=='window_items' and PacketReader(body).read_varint()==window)
        content=contents(payload);self.assertEqual(len(content[2]),39)
        props=[Reader(body).progress() for name,body in c.packets[start:] if name=='craft_progress_bar']
        self.assertEqual(props,[(window,k,v) for k,v in enumerate((machine.state.burn,machine.state.burn_total,machine.state.progress,machine.state.total))])
        return window
    async def test_tcp_combined_catalog_cooking_and_two_viewer_output_race(self):
        a,p=await self.client('Cook');b,q=await self.client('Viewer');entries=[]
        for name,body in a.packets:
            if name=='recipe_book_add':entries.extend(Reader(body).book()[0])
        self.assertEqual({e['index'] for e in entries},set(range(1137)))
        machine=self.processing.create();await self.processing.set_item(machine,0,self.item('raw_iron'))
        await self.processing.set_item(machine,1,self.item('coal'))
        await self.open(a,p,machine);await self.open(b,q,machine)
        start=len(a.packets);await self.tick(200);await a.barrier();await b.barrier()
        payload=next(body for name,body in a.packets[start:] if name=='window_items')
        self.assertEqual(contents(payload)[2][:3],(None,None,self.item('iron_ingot')))
        props={prop:value for window,prop,value in (Reader(body).progress() for name,body in a.packets[start:] if name=='craft_progress_bar')}
        self.assertEqual(props,{0:1401,1:1600,2:0,3:200})
        old=self.processing._sessions[q];oldstate=old.state
        await self.click(a,p,2);await self.click(b,q,2,state=oldstate)
        self.assertEqual(self.inventory.inventories[p].cursor,self.item('iron_ingot'))
        self.assertIsNone(self.inventory.inventories[q].cursor);self.assertIsNone(machine.items[2])
    async def test_tcp_autofill_and_missing_ghost_use_native_furnace_display(self):
        c,p=await self.client('Book');machine=self.processing.create();window=await self.open(c,p,machine)
        await self.inventory.set_item(p,9,self.item('raw_iron',3))
        recipe=self.processing.processing.by_name('iron_ingot_from_smelting_raw_iron')
        display=recipe.index+1030
        w=PacketWriter().write_varint(window).write_varint(display).write_bool(True)
        await c.send(CraftRecipeRequest.ID,w.getvalue());await c.barrier()
        self.assertEqual(machine.items[0],self.item('raw_iron',3));self.assertIsNone(self.inventory.inventories[p].slots[9])
        missing=self.processing.processing.by_name('gold_ingot_from_smelting_raw_gold');start=len(c.packets)
        w=PacketWriter().write_varint(window).write_varint(missing.index+1030).write_bool(False)
        await c.send(CraftRecipeRequest.ID,w.getvalue());await c.barrier()
        self.assertIsNone(machine.items[0]);self.assertIn(self.item('raw_iron',3),self.inventory.inventories[p].slots)
        ghost=next(body for name,body in c.packets[start:] if name=='craft_recipe_response')
        r=Reader(ghost);self.assertEqual(r.vi(),window);decoded=r.display()
        self.assertEqual(decoded['kind'],2);self.assertEqual(decoded['result'][:3],('stack',self.item('gold_ingot').item_id,1))
        self.assertEqual(r.at,len(ghost))
    async def test_tcp_native_block_ignites_and_uninstall_clears_only_processing_book(self):
        c,p=await self.client('Block');block=self.processing.data.by_name['furnace'];pos=(2,64,0)
        self.world.set_block(*pos,block.state(lit=False,facing='north'))
        w=PacketWriter().write_varint(0);write_position(w,pos)
        w.write_varint(1).write_float(.5).write_float(.5).write_float(.5).write_bool(False).write_bool(False).write_varint(7)
        await c.send(UseItemOn.ID,w.getvalue());await c.barrier()
        machine=self.processing._sessions[p].container
        await self.processing.set_item(machine,0,self.item('beef'));await self.processing.set_item(machine,1,self.item('coal'))
        start=len(c.packets);await self.tick(1);await c.barrier()
        update=next(body for name,body in c.packets[start:] if name=='block_change')
        r=PacketReader(update);r.read_long();self.assertEqual(r.read_varint(),self.world.get_block(*pos));self.assertFalse(r.remaining())
        self.assertTrue(block.properties(self.world.get_block(*pos))['lit'])
        start=len(c.packets);await self.ph.aclose();await c.barrier();catalog=[]
        self.assertIn('close_window',[name for name,body in c.packets[start:]])
        for name,body in c.packets[start:]:
            if name=='recipe_book_add':
                rows,reset=Reader(body).book()
                if reset:catalog=[]
                catalog.extend(rows)
        self.assertEqual(len(catalog),1030);self.assertFalse(self.processing._sessions)
    async def test_tcp_standalone_processing_book_after_crafting_removal(self):
        c,p=await self.client('OnlyCooking');start=len(c.packets);await self.ch.aclose();await c.barrier()
        rows=[]
        for name,body in c.packets[start:]:
            if name=='recipe_book_add':
                part,reset=Reader(body).book()
                if reset:rows=[]
                rows.extend(part)
        self.assertEqual(len(rows),107);machine=self.processing.create('smoker')
        await self.open(c,p,machine);await self.processing.set_item(machine,0,self.item('potato'))
        await self.processing.set_item(machine,1,self.item('coal'));await self.tick(100)
        await self.click(c,p,2,mode=1)
        self.assertIn(self.item('baked_potato'),self.inventory.inventories[p].slots)
