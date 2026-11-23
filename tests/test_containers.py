import asyncio
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcserver import (Server,ServerConfig,PlatformGenerator,CommandEvent,ContainerOpenEvent,
    ContainerClickEvent,BlocksChangedEvent,BlockBreakEvent)
from mcserver.modules.creative import CreativeModule
from mcserver.modules.containers import ContainerModule,_ClickPlan
from mcserver.modules.inventory import CreativeInventory
from mcserver.protocol import nbt
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import (ItemStack,OpenScreen,CloseScreen,ContainerContent,
    ContainerSlot,ContainerClick,CloseContainer,UseItemOn,BlockAck,PlayerDigging,PlayerInput,
    SetCreativeSlot,write_position)
from test_visibility import RecordingClient
from tools.fake_client import skip_network_nbt


def read_item(reader):
    count=reader.read_varint()
    if not count:return None
    item=ItemStack(reader.read_varint(),count)
    if reader.read_varint()!=0 or reader.read_varint()!=0:raise AssertionError('expected canonical components')
    return item


def contents(body):
    r=PacketReader(body)
    window,state=r.read_varint(),r.read_varint()
    items=tuple(read_item(r) for _ in range(r.read_varint()))
    cursor=read_item(r)
    if r.remaining():raise AssertionError('content trailing bytes')
    return window,state,items,cursor


class ContainerCodecTests(unittest.TestCase):
    def test_custom_only_ui_does_not_load_block_collision_metadata(self):
        server=Server();creative=CreativeModule(rules=False);server.install(creative)
        with patch('mcserver.modules.containers.interaction_data',side_effect=AssertionError('unexpected block metadata')):
            module=ContainerModule(creative,block_access=False);server.install(module)
            module.create(3)
        self.assertIsNone(module.data)
    def test_open_and_close_use_varint_ids_and_anonymous_component(self):
        w=PacketWriter();OpenScreen(300,5,nbt.text_component('Sandık')).write(w)
        r=PacketReader(w.getvalue())
        self.assertEqual((r.read_varint(),r.read_varint()),(300,5))
        self.assertEqual(skip_network_nbt(r),10);self.assertEqual(r.remaining(),0)
        w=PacketWriter();CloseScreen(300).write(w)
        r=PacketReader(w.getvalue());self.assertEqual(r.read_varint(),300);self.assertEqual(r.remaining(),0)
    def test_content_and_slot_preserve_arbitrary_window(self):
        w=PacketWriter();ContainerContent(7,(ItemStack(1,3),None),ItemStack(2),300).write(w)
        self.assertEqual(contents(w.getvalue()),(300,7,(ItemStack(1,3),None),ItemStack(2)))
        w=PacketWriter();ContainerSlot(8,90,ItemStack(1),300).write(w)
        r=PacketReader(w.getvalue());self.assertEqual((r.read_varint(),r.read_varint(),r.read_short(),read_item(r)),(300,8,90,ItemStack(1)))
        self.assertEqual(r.remaining(),0)
    def test_shared_click_layout_conserves_items_and_maps_offhand(self):
        inv=CreativeInventory();inv.slots[45]=ItemStack(2,3)
        container=SimpleNamespace(_slots=[ItemStack(1,30)]+[None]*8)
        session=SimpleNamespace(container=container,inventory=inv,state=0,drag=-1,drag_slots=0)
        plan=_ClickPlan(session);data=CreativeModule();server=Server();server.install(data)
        plan.click(0,0,1,data.data)
        self.assertIsNone(plan.slots[0]);self.assertEqual(plan.slots[44],ItemStack(1,30))
        plan.click(1,40,2,data.data)
        self.assertEqual(plan.slots[1],ItemStack(2,3));self.assertIsNone(plan.slots[45])
        self.assertEqual(sum(i.count for i in plan.slots if i),33)
    def test_drag_cannot_overwrite_a_different_item_changed_since_add(self):
        inv=CreativeInventory();module=CreativeModule();Server().install(module)
        inv.cursor=ItemStack(1,8)
        inv.click(-999,0,5,module.data);inv.click(9,1,5,module.data)
        inv.slots[9]=ItemStack(2,3)
        inv.click(-999,2,5,module.data)
        self.assertEqual(inv.slots[9],ItemStack(2,3));self.assertEqual(inv.cursor,ItemStack(1,8))


class ContainerNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32));self.server.default_instance=self.world
        self.creative=CreativeModule();self.provider=self.server.install(self.creative)
        self.module=ContainerModule(self.creative);self.handle=self.server.install(self.module)
        async def barrier(e):await e.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1]
        self.clients=[];self.seq=0
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.server.shutdown()
        self.assertFalse(self.module._sessions)
    async def client(self,name='Builder'):
        c=await RecordingClient.open(self.port);self.clients.append(c)
        await c.configure(name);await c.load();c.username=name
        return c
    def player(self,c):return next(p for instance in self.server.instances.values() for p in instance.players if p.username==c.username)
    def inventory(self,c):return self.creative.inventories[self.player(c)]
    async def content(self,c,start=0,window=None):
        body=await c.until('window_items',lambda b:window is None or PacketReader(b).read_varint()==window,start)
        result=contents(body)
        c.window,c.menu_state=result[0],result[1]
        return result
    async def open(self,c,container):
        start=len(c.packets)
        self.assertTrue(await self.module.open(self.player(c),container))
        body=await c.until('open_window',start=start);r=PacketReader(body)
        window,kind=r.read_varint(),r.read_varint();skip_network_nbt(r);self.assertEqual(r.remaining(),0)
        self.assertEqual(kind,container.rows-1)
        return await self.content(c,start,window)
    async def click(self,c,slot,button=0,mode=0,*,window=None,state=None,response=True):
        start=len(c.packets)
        w=PacketWriter().write_varint(c.window if window is None else window).write_varint(c.menu_state if state is None else state)
        w.write_short(slot).write_byte(button).write_varint(mode).write_varint(0).write_bool(False)
        await c.send(ContainerClick.ID,w.getvalue())
        if response:return await self.content(c,start,c.window)
        await c.barrier();return start
    async def close_window(self,c,window=None):
        start=len(c.packets)
        await c.send(CloseContainer.ID,PacketWriter().write_varint(c.window if window is None else window).getvalue())
        return await self.content(c,start,0)
    async def use_block(self,c,pos=(2,64,0)):
        self.seq+=1;start=len(c.packets)
        w=PacketWriter().write_varint(0);write_position(w,pos)
        w.write_varint(1).write_float(.5).write_float(1.).write_float(.5).write_bool(False).write_bool(False).write_varint(self.seq)
        await c.send(UseItemOn.ID,w.getvalue())
        await c.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==self.seq,start)
        return start
    async def test_all_six_layouts_and_shared_container_content(self):
        c=await self.client()
        for rows in range(1,7):
            container=self.module.create(rows,'Test')
            await self.module.set_item(container,rows*9-1,ItemStack(1,3))
            window,state,items,cursor=await self.open(c,container)
            self.assertEqual(len(items),rows*9+36);self.assertEqual(items[rows*9-1],ItemStack(1,3))
            self.assertEqual(items[rows*9+27],self.inventory(c).held)
        self.assertEqual(len(self.module._sessions),1)
    async def test_shared_pickup_split_place_and_peer_sync(self):
        a=await self.client();b=await self.client('Viewer');container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(1,9))
        await self.open(a,container);await self.open(b,container);start=len(b.packets)
        result=await self.click(a,0,1)
        self.assertEqual(result[2][0],ItemStack(1,4));self.assertEqual(result[3],ItemStack(1,5))
        peer=await self.content(b,start,b.window)
        self.assertEqual(peer[2][0],ItemStack(1,4));self.assertIsNone(peer[3])
        await self.click(a,1,1);self.assertEqual(container.get_item(1),ItemStack(1,1))
        self.assertEqual(self.inventory(a).cursor,ItemStack(1,4))
    async def test_shift_transfer_hotbar_and_offhand_share_canonical_inventory(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(1,10));await self.open(c,container)
        await self.click(c,0,mode=1)
        self.assertIsNone(container.get_item(0));self.assertEqual(self.inventory(c).slots[36].count,64)
        self.assertEqual(self.inventory(c).slots[44],ItemStack(1,10))
        await self.click(c,0,button=0,mode=2)
        self.assertEqual(container.get_item(0),ItemStack(1,64));self.assertIsNone(self.inventory(c).held)
        self.inventory(c).slots[45]=ItemStack(2,3)
        await self.click(c,1,button=40,mode=2)
        self.assertEqual(container.get_item(1),ItemStack(2,3));self.assertIsNone(self.inventory(c).slots[45])
    async def test_stale_state_and_old_window_packets_cannot_mutate_or_close_new_menu(self):
        c=await self.client();one=self.module.create(1);two=self.module.create(2)
        await self.module.set_item(one,0,ItemStack(1));await self.open(c,one)
        old_window=c.window;old_state=c.menu_state
        await self.click(c,0,state=old_state-1)
        self.assertEqual(one.get_item(0),ItemStack(1));self.assertIsNone(self.inventory(c).cursor)
        await self.open(c,two);new_window=c.window
        await self.click(c,0,window=old_window,state=old_state)
        self.assertEqual(c.window,new_window)
        await c.send(CloseContainer.ID,PacketWriter().write_varint(old_window).getvalue());await c.barrier()
        self.assertIs(self.module._sessions[self.player(c)].container,two)
    async def test_open_and_click_hooks_cancel_without_item_loss(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(1,6))
        remove=self.server.events.on(ContainerOpenEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.module.open(self.player(c),container));remove()
        await self.open(c,container)
        self.server.events.on(ContainerClickEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,0)
        self.assertEqual(container.get_item(0),ItemStack(1,6));self.assertIsNone(self.inventory(c).cursor)
    async def test_awaited_click_hook_stale_plan_cannot_overwrite_new_item(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(1,6));await self.open(c,container)
        async def change(e):
            await asyncio.sleep(0)
            await self.module.set_item(container,0,ItemStack(2,3))
        self.server.events.on(ContainerClickEvent,change)
        await self.click(c,0)
        await c.barrier()
        self.assertEqual(container.get_item(0),ItemStack(2,3));self.assertIsNone(self.inventory(c).cursor)
    async def test_click_hook_replacement_menu_remains_open(self):
        c=await self.client();old=self.module.create(1);new=self.module.create(2)
        await self.module.set_item(old,0,ItemStack(1));await self.open(c,old)
        async def replace(e):await self.module.open(e.player,new)
        self.server.events.on(ContainerClickEvent,replace)
        await self.click(c,0,response=False)
        self.assertIs(self.module._sessions[self.player(c)].container,new)
        self.assertEqual(old.get_item(0),ItemStack(1))
    async def test_drag_and_double_click_conserve_items(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(2,10));await self.open(c,container)
        await self.click(c,0)
        await self.click(c,-999,0,5,response=False)
        await self.click(c,1,1,5,response=False);await self.click(c,2,1,5,response=False)
        await self.click(c,-999,2,5)
        self.assertEqual((container.get_item(1),container.get_item(2)),(ItemStack(2,5),ItemStack(2,5)))
        await self.click(c,1);await self.click(c,1,0,6)
        self.assertEqual(self.inventory(c).cursor,ItemStack(2,10));self.assertIsNone(container.get_item(2))
    async def test_drops_are_corrected_and_close_returns_cursor_to_player(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(2,7));await self.open(c,container)
        await self.click(c,0,1,4);self.assertEqual(container.get_item(0),ItemStack(2,7))
        await self.click(c,0)
        await self.click(c,-999,0,5,response=False);await self.click(c,1,1,5,response=False)
        await self.click(c,-999)
        await self.click(c,-999,2,5)
        self.assertIsNone(container.get_item(1))
        self.assertEqual(self.inventory(c).cursor,ItemStack(2,7))
        content=await self.close_window(c)
        self.assertIsNone(content[3]);self.assertIn(ItemStack(2,7),content[2][9:45])
        self.assertNotIn(self.player(c),self.module._sessions)
    async def test_full_inventory_close_keeps_cursor_without_silent_discard(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(2,7));await self.open(c,container)
        await self.click(c,0)
        inv=self.inventory(c);inv.slots[9:45]=[ItemStack(1,64)]*36
        content=await self.close_window(c)
        self.assertEqual(content[3],ItemStack(2,7))
        content=await self.open(c,container);self.assertEqual(content[3],ItemStack(2,7))
    async def test_barrel_open_close_and_nonempty_break_protection(self):
        state=self.module.data.by_name['barrel'].default
        self.world.set_block(2,64,0,state)
        c=await self.client();start=await self.use_block(c)
        content=await self.content(c,start)
        session=self.module._sessions[self.player(c)];container=session.container
        self.assertTrue(self.module.data.properties(self.world.get_block(2,64,0))['open'])
        await self.module.set_item(container,0,ItemStack(1,3));await self.content(c,len(c.packets),c.window)
        await self.close_window(c)
        self.assertFalse(self.module.data.properties(self.world.get_block(2,64,0))['open'])
        self.seq+=1;start=len(c.packets)
        w=PacketWriter().write_varint(0);write_position(w,(2,64,0));w.write_byte(1).write_varint(self.seq)
        await c.send(PlayerDigging.ID,w.getvalue())
        await c.until('acknowledge_player_digging',start=start)
        self.assertEqual(self.module.data.block(self.world.get_block(2,64,0)).name,'barrel')
        self.assertEqual(container.get_item(0),ItemStack(1,3))
    async def test_blocked_chest_does_not_allocate_and_sneak_delegates_to_placement(self):
        self.world.set_block(2,64,0,self.module.data.by_name['chest'].default);self.world.set_block(2,65,0,1)
        c=await self.client();await self.use_block(c)
        self.assertFalse(self.module._containers);self.assertFalse(self.module._sessions)
        self.world.set_block(2,65,0,0)
        await c.send(PlayerInput.ID,b'\x20');await self.use_block(c)
        self.assertFalse(self.module._sessions);self.assertEqual(self.world.get_block(2,65,0),1)
    async def test_anchored_screen_closes_on_distance(self):
        self.world.set_block(2,64,0,self.module.data.by_name['barrel'].default)
        c=await self.client();opened=await self.use_block(c);await self.content(c,opened)
        player=self.player(c);old_window=c.window;start=len(c.packets)
        await player.teleport(20.,64.,.5)
        await c.until('close_window',lambda b:PacketReader(b).read_varint()==old_window,start)
        self.assertNotIn(player,self.module._sessions)
    async def test_budgets_owner_checks_and_removal_preserve_content(self):
        c=await self.client();self.module.max_containers=1
        container=self.module.create(1)
        with self.assertRaises(MemoryError):self.module.create()
        with self.assertRaises(ValueError):await self.module.set_item(container,0,ItemStack(1,65))
        await self.module.set_item(container,0,ItemStack(1))
        with self.assertRaises(ValueError):self.module.remove(container)
        await self.open(c,container)
        with self.assertRaises(ValueError):self.module.remove(container)
        await self.close_window(c);await self.module.set_item(container,0,None);self.module.remove(container)
        self.assertEqual(len(self.module._containers),0)
    async def test_inventory_provider_updates_visible_player_slots(self):
        c=await self.client();container=self.module.create(1);await self.open(c,container)
        start=len(c.packets)
        w=PacketWriter().write_short(36).write_varint(3).write_varint(2).write_varint(0).write_varint(0)
        await c.send(SetCreativeSlot.ID,w.getvalue())
        result=await self.content(c,start,c.window)
        self.assertEqual(result[2][9+27],ItemStack(2,3))
    async def test_async_removal_closes_clients_and_unlinks_provider_cleanup(self):
        c=await self.client();container=self.module.create(1);await self.open(c,container)
        with self.assertRaises(RuntimeError):self.provider.uninstall()
        with self.assertRaises(RuntimeError):self.handle.uninstall()
        start=len(c.packets);await self.handle.aclose()
        await c.until('close_window',start=start)
        self.assertFalse(self.module._sessions);self.assertFalse(container._viewers)
        self.assertFalse(self.provider._async_cleanups)
        self.provider.uninstall();self.assertFalse(self.creative.inventories)
    async def test_provider_aclose_also_closes_dependent_screens(self):
        c=await self.client();container=self.module.create(1);await self.open(c,container)
        start=len(c.packets);await self.provider.aclose()
        await c.until('close_window',start=start)
        self.assertFalse(self.module._active);self.assertFalse(self.module._sessions)
        self.assertTrue(self.handle._closed)

    async def test_two_awaited_pickups_cannot_duplicate_the_shared_stack(self):
        a=await self.client();b=await self.client('Viewer');container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(2,7));await self.open(a,container);await self.open(b,container)
        entered,resume=asyncio.Event(),asyncio.Event()
        async def delayed(e):
            if e.player is self.player(a):entered.set();await resume.wait()
        self.server.events.on(ContainerClickEvent,delayed)
        pending=asyncio.create_task(self.click(a,0))
        try:
            await asyncio.wait_for(entered.wait(),2)
            await self.click(b,0);resume.set();await pending
            self.assertIsNone(container.get_item(0));self.assertIsNone(self.inventory(a).cursor)
            self.assertEqual(self.inventory(b).cursor,ItemStack(2,7))
        finally:
            resume.set()
            if not pending.done():pending.cancel()
            await asyncio.gather(pending,return_exceptions=True)
    async def test_empty_block_break_closes_viewers_and_releases_storage(self):
        self.world.set_block(2,64,0,self.module.data.by_name['barrel'].default)
        a=await self.client();b=await self.client('Breaker')
        start=await self.use_block(a);await self.content(a,start);window=a.window
        start_a=len(a.packets);start_b=len(b.packets);self.seq+=1
        w=PacketWriter().write_varint(0);write_position(w,(2,64,0));w.write_byte(1).write_varint(self.seq)
        await b.send(PlayerDigging.ID,w.getvalue());await b.until('acknowledge_player_digging',start=start_b)
        await a.until('close_window',lambda body:PacketReader(body).read_varint()==window,start_a)
        self.assertEqual(self.world.get_block(2,64,0),0)
        self.assertFalse(self.module._containers);self.assertFalse(self.module._blocks)
    async def test_block_container_keys_isolate_instances(self):
        from mcserver import PlayerLoginEvent
        other=self.server.create_instance('other',PlatformGenerator(radius=32))
        state=self.module.data.by_name['barrel'].default
        for instance in (self.world,other):instance.set_block(2,64,0,state)
        self.server.events.on(PlayerLoginEvent,lambda e:setattr(e,'instance',other) if e.player.username=='Other' else None)
        a=await self.client();b=await self.client('Other')
        opened=await self.use_block(a);await self.content(a,opened)
        first=self.module._sessions[self.player(a)].container
        await self.module.set_item(first,0,ItemStack(2,7));await self.content(a,len(a.packets),a.window)
        opened=await self.use_block(b);content=await self.content(b,opened)
        self.assertIsNone(content[2][0]);self.assertEqual(len(self.module._blocks),2)
        self.assertFalse(await self.module.open(self.player(b),first))
    async def test_slow_viewer_is_closed_without_losing_committed_items(self):
        a=await self.client();b=await self.client('Slow');container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(2,7));await self.open(a,container);await self.open(b,container)
        self.server.cfg.write_timeout=.01
        async def blocked():await asyncio.sleep(.2)
        with patch.object(self.player(b).connection.writer,'drain',blocked):
            await self.click(a,0)
        await a.barrier()
        self.assertEqual(self.inventory(a).cursor,ItemStack(2,7));self.assertIsNone(container.get_item(0))
        self.assertFalse(self.player(a).connection.closing)
    async def test_hidden_offhand_cannot_be_addressed_as_a_visible_slot(self):
        c=await self.client();container=self.module.create(1);self.inventory(c).slots[45]=ItemStack(2,3)
        await self.open(c,container);result=await self.click(c,45)
        self.assertEqual(len(result[2]),45);self.assertIsNone(result[3])
        self.assertEqual(self.inventory(c).slots[45],ItemStack(2,3))
    async def test_uninstall_in_click_hook_does_not_apply_the_pending_plan(self):
        c=await self.client();container=self.module.create(1)
        await self.module.set_item(container,0,ItemStack(2,7));await self.open(c,container)
        async def remove(e):await self.handle.aclose()
        self.server.events.on(ContainerClickEvent,remove)
        await self.click(c,0,response=False)
        self.assertEqual(container.get_item(0),ItemStack(2,7));self.assertIsNone(self.inventory(c).cursor)
        self.assertFalse(self.module._sessions)


    async def test_idle_watchers_are_lazy_and_repeated_child_removal_does_not_leak(self):
        from mcserver import InventoryChangeEvent,PlayerPositionEvent,PlayerViewEvent
        self.assertFalse(self.server.events.has(InventoryChangeEvent))
        self.assertFalse(self.server.events.has(PlayerPositionEvent))
        c=await self.client();container=self.module.create(1)
        await self.open(c,container)
        self.assertTrue(self.server.events.has(InventoryChangeEvent))
        self.assertFalse(self.server.events.has(PlayerPositionEvent))
        await self.close_window(c)
        self.assertFalse(self.server.events.has(InventoryChangeEvent))
        self.assertFalse(self.module._watchers)
        await self.handle.aclose()
        for _ in range(20):
            module=ContainerModule(self.creative,block_access=False);handle=self.server.install(module)
            await handle.aclose()
        self.assertFalse(self.provider._async_cleanups)
        self.assertFalse(self.creative._container_modules)
    async def test_open_hook_removal_cannot_open_a_removed_container(self):
        c=await self.client();container=self.module.create(1)
        self.server.events.on(ContainerOpenEvent,lambda e:self.module.remove(e.container))
        self.assertFalse(await self.module.open(self.player(c),container))
        self.assertFalse(self.module._sessions)


if __name__=='__main__':unittest.main()
