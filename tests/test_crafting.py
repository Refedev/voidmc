import asyncio
import json
from pathlib import Path
import unittest

from mcserver import (Server,ServerConfig,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent,CraftEvent,
    ItemDropEvent,InventoryChangeEvent,InventoryScreenEvent,CommandEvent,PlayerWorldResetEvent,PlayerDeathEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.crafting import CraftingModule
from mcserver.protocol.state import State
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import (ItemStack,ContainerClick,CloseContainer,UseItemOn,SetCreativeSlot,write_position)
from mcserver.protocol.packets.crafting import CraftRecipeRequest,RecipeBookState
from mcserver.world.recipes import recipe_data
from test_survival import Clock,Writer
from test_visibility import RecordingClient
from crafting_wire import Reader

FIXTURE=json.loads((Path(__file__).parent/'data/crafting_wire.json').read_text(encoding='utf-8'))


class CraftingWireTests(unittest.TestCase):
    def test_codecs_match_independent_target_schema_bytes(self):
        from mcserver.protocol.packets import crafting
        for row in FIXTURE['cases']:
            cls=getattr(crafting,row['class']);self.assertEqual(cls.ID,row['id'])
            args=dict(row['args'])
            for key in ('body','display'):
                if key in args:args[key]=bytes.fromhex(args[key])
            expected=bytes.fromhex(row['hex'])
            if row['direction']=='toServer':
                r=PacketReader(expected);self.assertEqual(cls.read(r),cls(**args));self.assertFalse(r.remaining())
            else:
                w=PacketWriter();cls(**args).write(w);self.assertEqual(w.getvalue(),expected)
    def test_recipe_book_binary_has_verified_template_order_and_requirements(self):
        sample,replace=Reader(bytes.fromhex(FIXTURE['sample_book'])).book()
        self.assertTrue(replace);self.assertEqual(sample[0]['display']['result'],('stack',FIXTURE['sample_items']['oak_planks'],4,{}))
        self.assertEqual(sample[0]['index'],300);self.assertEqual(sample[0]['requirements'],[(FIXTURE['sample_items']['oak_log'],)])
        recipes=recipe_data();all_entries=[]
        for i in range(recipes.book.count):
            entries,replace=Reader(recipes.book.get(i)).book();self.assertEqual(replace,i==0);all_entries.extend(entries)
        self.assertEqual(len(all_entries),1030)
        for entry in all_entries:
            r=recipes.recipe(entry['index']);output=entry['display']['result']
            self.assertEqual(output[0:3],('stack',r.result.item_id,r.result.count))
            self.assertEqual(output[3].get(53,()),r.result.stew_effects)
            self.assertEqual(entry['requirements'],[recipes.options(t) for t in r.tokens if t])
            self.assertEqual(entry['display']['size'],(r.width,r.height))
            self.assertEqual(entry['flags'],0)


class RecipeDataTests(unittest.TestCase):
    def setUp(self):self.r=recipe_data();self.d=self.r.items
    def item(self,name,count=1):return ItemStack(self.d.item_id(name),count)
    def test_every_regular_target_recipe_matches_its_materials(self):
        for index in range(self.r.metadata['recipes']):
            recipe=self.r.recipe(index);grid=[None]*9
            cells=[y*3+x for y in range(recipe.height) for x in range(recipe.width)] if recipe.width else list(range(recipe.count))
            for cell,token in zip(cells,recipe.tokens):
                if token:grid[cell]=ItemStack(self.r.options(token)[0])
            self.assertIsNotNone(self.r.match_recipe(recipe,grid,3),self.r.name(index))
            found=self.r.match(grid,3);self.assertIsNotNone(found,self.r.name(index))
            self.assertTrue(self.d.valid_item(found.recipe.result))
    def test_shaped_recipe_translation_mirror_and_extra_cells(self):
        bow=self.r.by_name('bow');grid=[None]*9
        for y in range(3):
            for x in range(3):
                token=bow.tokens[y*3+(2-x)]
                if token:grid[y*3+x]=ItemStack(self.r.options(token)[0])
        self.assertIsNotNone(self.r.match_recipe(bow,grid,3))
        grid[0]=self.item('diamond');self.assertIsNone(self.r.match_recipe(bow,grid,3))
        stick=self.r.by_name('stick');grid=[None,self.item('oak_planks'),None,self.item('birch_planks')]
        self.assertIsNotNone(self.r.match_recipe(stick,grid,2))
    def test_overlap_matching_consumes_each_input_once(self):
        recipe=self.r.by_name('mushroom_stew')
        grid=(self.item('red_mushroom'),self.item('brown_mushroom'),self.item('bowl'),None)
        self.assertIsNotNone(self.r.match_recipe(recipe,grid,2))
        self.assertIsNone(self.r.match_recipe(recipe,(grid[0],grid[0],grid[2],None),2))
    def test_stew_effect_patch_retains_target_effect_and_duration(self):
        recipe=self.r.by_name('suspicious_stew_from_poppy')
        self.assertEqual(recipe.result.stew_effects,((15,100),));self.assertTrue(self.d.valid_item(recipe.result))
        self.assertFalse(self.d.valid_item(ItemStack(recipe.result.item_id,1,((53,b'\x01\x28\x01'),))))


class CraftingTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.inventory=PlayerInventoryModule();self.provider=self.server.install(self.inventory)
        self.clock=Clock();self.items=ItemEntitiesModule(self.inventory,auto_tick=False,physics=False,clock=self.clock)
        self.item_handle=self.server.install(self.items);self.module=CraftingModule(self.inventory)
        self.handle=self.server.install(self.module);self.containers=ContainerModule(self.inventory);self.server.install(self.containers)
        self.c=Connection(self.server,asyncio.StreamReader(),Writer());self.c.set_state(State.PLAY)
        self.c.username='Crafter';self.c.uuid=offline_uuid('Crafter');self.c.entity_id=self.server.next_entity_id()
        h=self.c.play;h.instance=self.world;h.joined=True;h.x,h.y,h.z=.5,64.,.5;h.on_ground=True
        h.player.game_mode=0;h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.player=h.player;self.world.players.add(self.player)
        await self.server.events.emit(PlayerJoinEvent(self.player));self.inv=self.inventory.inventories[self.player]
    async def asyncTearDown(self):
        await self.c.play.on_close();await self.c.close();await self.server.shutdown()
        self.assertFalse(self.module._sessions);self.assertFalse(self.module._book_writers);self.assertEqual(self.items.reserved_count,0)
    def item(self,name,count=1,**kwargs):return self.inventory.item(name,count,**kwargs)
    async def send(self,packet):
        event=await self.server.events.emit(PacketReceiveEvent(self.c,packet));self.assertTrue(event.cancelled)
    async def click(self,slot,button=0,mode=0,window=None,state=None):
        session=self.module._sessions.get(self.player)
        if window is None:window=session.window if session else 0
        if state is None:state=session.state if session else self.inv.state
        await self.send(ContainerClick(window,state,slot,button,mode))
    async def grid(self,names):
        for slot,value in enumerate(names,1):
            item=self.item(*value) if isinstance(value,tuple) else self.item(value) if value else None
            await self.inventory.set_item(self.player,slot,item)
    async def test_2x2_log_plank_stick_table_progression(self):
        await self.grid([('oak_log',2),None,None,None]);self.assertEqual(self.inv.slots[0],self.item('oak_planks',4))
        await self.click(0);self.assertEqual(self.inv.cursor,self.item('oak_planks',4));self.assertEqual(self.inv.slots[1],self.item('oak_log'))
        await self.click(9);await self.click(0);await self.click(9)
        self.assertEqual(self.inv.slots[9],self.item('oak_planks',8));self.assertIsNone(self.inv.slots[0]);self.assertIsNone(self.inv.slots[1])
        recipe=self.module.recipes.by_name('crafting_table')
        await self.send(CraftRecipeRequest(0,recipe.index,True));self.assertEqual(self.inv.slots[0],self.item('crafting_table'))
        await self.click(0,mode=1);self.assertIn(self.item('crafting_table',2),self.inv.slots)
    async def test_output_is_read_only_and_double_click_cannot_collect_preview(self):
        await self.grid([('oak_log',2)]);self.inv.cursor=self.item('diamond',3)
        await self.click(0);self.assertEqual(self.inv.cursor,self.item('diamond',3));self.assertEqual(self.inv.slots[1],self.item('oak_log',2))
        self.inv.cursor=self.item('oak_planks');await self.click(0,mode=6)
        self.assertEqual(self.inv.cursor,self.item('oak_planks'));self.assertEqual(self.inv.slots[1],self.item('oak_log',2))
    async def test_shift_crafting_stops_at_inventory_capacity(self):
        await self.grid([('oak_log',64)])
        for i in range(9,45):self.inv.slots[i]=self.item('stone',64)
        self.inv.slots[9]=self.item('oak_planks',59);self.inv.bump();await self.click(0,mode=1)
        self.assertEqual(self.inv.slots[9],self.item('oak_planks',63));self.assertEqual(self.inv.slots[1],self.item('oak_log',63))
    async def test_drag_into_inputs_keeps_state_until_drag_completes(self):
        self.inv.cursor=self.item('oak_planks',8);before=self.inv.state
        await self.click(-999,0,5);await self.click(1,1,5);await self.click(3,1,5)
        self.assertEqual(self.inv.state,before);await self.click(-999,2,5)
        self.assertEqual(self.inv.slots[1],self.item('oak_planks',4));self.assertEqual(self.inv.slots[3],self.item('oak_planks',4))
        self.assertIsNone(self.inv.cursor);self.assertEqual(self.inv.slots[0],self.item('stick',4))
    async def test_result_number_key_and_creative_clone_policy(self):
        await self.grid(['oak_log']);await self.click(0,0,2)
        self.assertEqual(self.inv.slots[36],self.item('oak_planks',4));self.assertIsNone(self.inv.slots[1])
        await self.grid(['oak_log']);await self.click(0,2,3);self.assertIsNone(self.inv.cursor)
        self.player.game_mode=1;await self.click(0,2,3)
        self.assertEqual(self.inv.cursor,self.item('oak_planks',64));self.assertEqual(self.inv.slots[1],self.item('oak_log'))
    async def test_result_throw_capacity_cancel_and_source_snapshot(self):
        await self.grid([('oak_log',3)]);self.items.max_items=0;await self.click(0,0,4)
        self.assertEqual(self.inv.slots[1],self.item('oak_log',3));self.assertFalse(self.items.items)
        self.items.max_items=1024;remove=self.server.events.on(CraftEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(0);remove();self.assertIsNone(self.inv.cursor)
        def replace(e):self.inv.slots[1]=self.item('birch_log');self.inv.bump()
        remove=self.server.events.on(CraftEvent,replace);await self.click(0);remove()
        self.assertEqual(self.inv.slots[1],self.item('birch_log'));self.assertIsNone(self.inv.cursor)
        await self.click(0,1,4);self.assertIsNone(self.inv.slots[1]);self.assertEqual(tuple(i.stack for i in self.items.items),(self.item('birch_planks',4),))
    async def test_3x3_table_book_fill_and_craft_wooden_pickaxe(self):
        await self.inventory.give(self.player,self.item('oak_planks',9));await self.inventory.give(self.player,self.item('stick',4))
        self.assertTrue(await self.module.open(self.player));session=self.module._sessions[self.player]
        recipe=self.module.recipes.by_name('wooden_pickaxe');await self.send(CraftRecipeRequest(session.window,recipe.index,False))
        self.assertEqual(session.grid[:3],[self.item('oak_planks')]*3);self.assertEqual(session.result,self.item('wooden_pickaxe'))
        await self.click(0);self.assertEqual(self.inv.cursor,self.item('wooden_pickaxe'));self.assertFalse(any(session.grid))
    async def test_make_all_autofill_respects_shared_material_counts(self):
        await self.inventory.give(self.player,self.item('oak_planks',13));await self.inventory.give(self.player,self.item('stick',9))
        await self.module.open(self.player);s=self.module._sessions[self.player];r=self.module.recipes.by_name('wooden_pickaxe')
        await self.send(CraftRecipeRequest(s.window,r.index,True))
        self.assertEqual([x.count for x in s.grid if x],[4]*5)
        await self.click(0,mode=1);self.assertEqual(sum(x.count for x in self.inv.slots[9:45] if x and x.item_id==self.item('wooden_pickaxe').item_id),4)
    async def test_unavailable_book_recipe_preserves_inputs_and_items(self):
        await self.grid(['oak_log']);before=tuple(self.inv.slots)
        r=self.module.recipes.by_name('diamond_pickaxe');await self.send(CraftRecipeRequest(0,r.index,True))
        self.assertEqual(tuple(self.inv.slots),before)
    async def test_close_returns_inputs_and_result_is_never_an_item(self):
        await self.grid([('oak_log',3)]);await self.send(CloseContainer(0))
        self.assertFalse(any(self.inv.slots[:5]));self.assertIn(self.item('oak_log',3),self.inv.slots[9:45])
        self.assertFalse(any(x and x.item_id==self.item('oak_planks').item_id for x in self.inv.slots[9:45]))
    async def test_closed_full_inventory_keeps_bounded_returns_until_room(self):
        await self.module.open(self.player);session=self.module._sessions[self.player]
        session.grid[0]=self.item('oak_log',3);session.version+=1
        for i in range(9,45):self.inv.slots[i]=self.item('stone',64)
        self.inv.bump();self.items.max_items=0;await self.send(CloseContainer(session.window))
        self.assertNotIn(self.player,self.module._sessions);self.assertEqual(self.inventory.pending_items(self.player),(self.item('oak_log',3),))
        self.assertFalse(await self.module.open(self.player))
        await self.inventory.set_item(self.player,9,None)
        self.assertFalse(self.inventory.pending_items(self.player));self.assertEqual(self.inv.slots[9],self.item('oak_log',3))
    async def test_screens_share_ids_and_stale_table_click_cannot_touch_container(self):
        await self.module.open(self.player);old=self.module._sessions[self.player]
        container=self.containers.create(1);await self.containers.set_item(container,0,self.item('diamond',2))
        self.assertTrue(await self.containers.open(self.player,container));current=self.containers._sessions[self.player]
        self.assertNotEqual(old.window,current.window);self.assertFalse(self.module._sessions)
        await self.send(ContainerClick(old.window,old.state,0,0,0));self.assertEqual(container.get_item(0),self.item('diamond',2));self.assertIsNone(self.inv.cursor)
        self.assertTrue(await self.module.open(self.player));self.assertFalse(self.containers._sessions)
    async def test_async_drop_hook_change_aborts_craft_and_releases_reservation(self):
        await self.grid([('oak_log',2)]);entered=asyncio.Event();release=asyncio.Event()
        async def pause(e):entered.set();await release.wait()
        self.server.events.on(ItemDropEvent,pause)
        task=asyncio.create_task(self.click(0,0,4));await asyncio.wait_for(entered.wait(),1)
        self.assertEqual(self.items.reserved_count,1);self.inv.cursor=self.item('diamond');self.inv.bump();release.set();await task
        self.assertEqual(self.inv.slots[1],self.item('oak_log',2));self.assertFalse(self.items.items);self.assertEqual(self.items.reserved_count,0)
    async def test_provider_removal_returns_table_inputs_and_removes_book_state(self):
        await self.module.open(self.player);s=self.module._sessions[self.player];s.grid[0]=self.item('oak_log',3)
        await self.handle.aclose();self.assertFalse(self.module._sessions);self.assertIn(self.item('oak_log',3),self.inv.slots)
        self.assertFalse(hasattr(self.inventory,'_crafting_service'));self.assertFalse(self.module._settings)
    async def test_death_hook_prevents_output_and_reset_keeps_materials(self):
        await self.grid(['oak_log'])
        async def die(e):await self.server.events.emit(PlayerDeathEvent(self.player,'test',None,'test'))
        self.server.events.on(CraftEvent,die);await self.click(0)
        self.assertIsNone(self.inv.cursor);self.assertFalse(any(self.inv.slots[:5]))
        self.assertIn(self.item('oak_log'),(*self.inventory.pending_items(self.player),*self.inv.slots[9:45]))
    async def test_cake_returns_buckets_to_grid(self):
        await self.module.open(self.player);s=self.module._sessions[self.player]
        s.grid[:]=[self.item(n) for n in ('milk_bucket','milk_bucket','milk_bucket','sugar','egg','sugar','wheat','wheat','wheat')];s.version+=1
        await self.module.sync(self.player,force=True);await self.click(0)
        self.assertEqual(self.inv.cursor,self.item('cake'));self.assertEqual(s.grid[:3],[self.item('bucket')]*3);self.assertFalse(any(s.grid[3:]))
    async def test_bottle_remainders_overflow_is_reserved_with_output(self):
        await self.grid([('honey_bottle',2)]*4)
        for i in range(9,45):self.inv.slots[i]=self.item('stone',64)
        self.inv.bump();self.items.max_items=0;await self.click(0)
        self.assertIsNone(self.inv.cursor);self.assertEqual(self.inv.slots[1],self.item('honey_bottle',2))
        self.items.max_items=1024;await self.click(0)
        self.assertEqual(self.inv.cursor,self.item('honey_block'));self.assertEqual(self.inv.slots[1],self.item('honey_bottle'))
        self.assertEqual(sum(e.stack.count for e in self.items.items if e.stack.item_id==self.item('glass_bottle').item_id),4)
    async def test_table_anchor_removal_and_world_reset_keep_inputs(self):
        self.world.set_block(2,64,0,self.module.recipes.metadata['station_state'])
        await self.send(UseItemOn(0,(2,64,0),1,(.5,.5,.5),False,False,1));s=self.module._sessions[self.player]
        s.grid[0]=self.item('oak_log',2);s.version+=1
        self.world.set_block(2,64,0,0);await self.click(0)
        self.assertFalse(self.module._sessions);self.assertIn(self.item('oak_log',2),self.inv.slots)
        await self.grid(['oak_log']);await self.server.events.emit(PlayerWorldResetEvent(self.player))
        self.assertIsNone(self.inv.slots[0])
        self.assertEqual(sum(item.count for item in (*self.inventory.pending_items(self.player),*self.inv.slots[9:45]) if item and item.item_id==self.item('oak_log').item_id),3)
    async def test_reentrant_removal_during_book_refresh_releases_screen_without_deadlock(self):
        from unittest.mock import patch
        from mcserver.protocol.packets.crafting import RecipeBookAdd
        await self.module.open(self.player);s=self.module._sessions[self.player];s.grid[0]=self.item('oak_log')
        original=Connection.send;triggered=False
        async def send(target,packet):
            nonlocal triggered
            await original(target,packet)
            if target is self.c and isinstance(packet,RecipeBookAdd) and not triggered:
                triggered=True;await self.handle.aclose()
        with patch.object(Connection,'send',send):
            await asyncio.wait_for(self.module.on_join(PlayerJoinEvent(self.player)),1)
        self.assertTrue(triggered);self.assertTrue(self.c.closing);self.assertFalse(self.module._sessions)
        self.assertFalse(self.module._book_writers);self.assertFalse(self.module._sending)
        self.assertIn(self.item('oak_log'),self.inv.slots)
    async def test_open_failure_releases_claim_and_lazy_world_watchers(self):
        from unittest.mock import patch
        from mcserver.protocol.packets.gameplay import OpenScreen
        original=Connection.send
        async def send(target,packet):
            if target is self.c and isinstance(packet,OpenScreen):raise ConnectionError('simulated close')
            await original(target,packet)
        with patch.object(Connection,'send',send):self.assertFalse(await self.module.open(self.player))
        self.assertFalse(self.module._sessions);self.assertFalse(self.module._watchers)
        self.assertIsNone(self.inventory.menu_token(self.player));self.assertEqual(self.module._pending_opens,0)
    async def test_pending_open_counts_against_screen_limit(self):
        self.module.max_screens=1;entered=asyncio.Event();release=asyncio.Event()
        async def pause(e):entered.set();await release.wait()
        remove=self.server.events.on(InventoryScreenEvent,pause)
        task=asyncio.create_task(self.module.open(self.player));await asyncio.wait_for(entered.wait(),1)
        self.assertFalse(await self.module.open(self.player));self.assertEqual(self.module._pending_opens,1)
        release.set();self.assertTrue(await task);remove()
        self.assertEqual(len(self.module._sessions),1);self.assertEqual(self.module._pending_opens,0)
    async def test_no_idle_task_or_world_watchers_and_locks_are_released(self):
        before=len(asyncio.all_tasks());self.assertFalse(self.module._watchers)
        await self.module.open(self.player);self.assertEqual(len(self.module._watchers),3)
        await self.module.close_player(self.player)
        self.assertFalse(self.module._watchers);self.assertFalse(self.module._locks)
        self.assertEqual(len(asyncio.all_tasks()),before)


class CraftingNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0);self.server.default_instance=self.world
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.items=ItemEntitiesModule(self.inventory,auto_tick=False,physics=False);self.server.install(self.items)
        self.module=CraftingModule(self.inventory);self.handle=self.server.install(self.module)
        self.containers=ContainerModule(self.inventory);self.server.install(self.containers)
        async def barrier(e):
            if e.command == 'barrier':
                await e.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[]
    async def asyncTearDown(self):
        for client in self.clients:await client.close()
        await self.server.shutdown()
    async def client(self,name):
        c=await RecordingClient.open(self.port);self.clients.append(c);c.username=name
        await c.configure(name);await c.load();await c.barrier()
        player=next(p for p in self.world.players if p.username==name);return c,player
    async def click(self,c,player,slot,button=0,mode=0,window=None,state=None):
        session=self.module._sessions.get(player);inv=self.inventory.inventories[player]
        window=session.window if window is None and session else 0 if window is None else window
        state=session.state if state is None and session else inv.state if state is None else state
        body=PacketWriter().write_varint(window).write_varint(state).write_short(slot).write_byte(button).write_varint(mode).write_varint(0).write_bool(False)
        await c.send(ContainerClick.ID,body.getvalue());await c.barrier()
    async def test_recipe_command_deltas_are_private_and_guard_only_autofill(self):
        from mcserver import PermissionsModule, CommandModule
        from mcserver.protocol.packets.play import ChatCommand
        from mcserver.protocol.packets.crafting import RecipeSeen
        self.inventory._context.provide('inventory', self.inventory)
        self.server.install(PermissionsModule(ops=('Alpha',), default_level=0))
        commands = CommandModule()
        self.server.install(commands)
        a, p = await self.client('Alpha')
        b, q = await self.client('Beta')
        book = self.module.book
        index = self.module.recipes.by_name('oak_planks').index
        self.assertIn('minecraft:oak_planks', commands._suggest_recipes(p, 'minecraft:oak_pl'))
        self.assertLessEqual(len(commands._suggest_recipes(p, '')), 64)
        a.packets.clear()
        b.packets.clear()
        async def command(client, line):
            await client.send(ChatCommand.ID, PacketWriter().write_string(line).getvalue())
            await client.barrier()
        await command(b, 'recipe take @a *')
        self.assertTrue(book.knows(q, '*'))
        await command(a, 'recipe take @s minecraft:oak_planks')
        await b.barrier()
        self.assertFalse(book.knows(p, 'oak_planks'))
        self.assertTrue(book.knows(q, 'oak_planks'))
        self.assertNotIn('recipe_book_remove', [n for n, _ in b.packets])
        self.assertEqual([body for n, body in a.packets if n == 'recipe_book_remove'],
                         [PacketWriter().write_varint(1).write_varint(index).getvalue()])
        await self.inventory.set_item(p, 9, self.inventory.item('oak_log', 3))
        request = PacketWriter().write_varint(0).write_varint(index).write_bool(False).getvalue()
        await a.send(CraftRecipeRequest.ID, request)
        await a.barrier()
        inv = self.inventory.inventories[p]
        self.assertEqual(inv.slots[9], self.inventory.item('oak_log', 3))
        self.assertIsNone(inv.slots[1])
        self.assertNotIn('craft_recipe_response', [n for n, _ in a.packets])
        await self.click(a, p, 9)
        await self.click(a, p, 1)
        self.assertEqual(inv.slots[0], self.inventory.item('oak_planks', 4))
        await command(a, 'recipe give @s oak_planks')
        [(rows, reset)] = [Reader(body).book() for n, body in a.packets if n == 'recipe_book_add']
        self.assertFalse(reset)
        self.assertEqual([(row['index'], row['flags']) for row in rows], [(index, 2)])
        await a.send(RecipeSeen.ID, PacketWriter().write_varint(index).getvalue())
        await a.barrier()
        self.assertFalse(book._highlights or book._hidden)

    async def test_tcp_book_and_2x2_result_consumption(self):
        c,p=await self.client('Crafter');entries=[]
        for name,body in c.packets:
            if name=='recipe_book_add':entries.extend(Reader(body).book()[0])
        self.assertEqual(len(entries),1030);self.assertEqual({e['index'] for e in entries},set(range(1030)))
        await self.inventory.set_item(p,9,self.inventory.item('oak_log',3));await c.barrier()
        await self.click(c,p,9);await self.click(c,p,1)
        inv=self.inventory.inventories[p];self.assertEqual(inv.slots[0],self.inventory.item('oak_planks',4))
        await self.click(c,p,0);self.assertEqual(inv.cursor,self.inventory.item('oak_planks',4));self.assertEqual(inv.slots[1],self.inventory.item('oak_log',2))
    async def test_tcp_two_table_screens_and_stale_id_isolation(self):
        a,p=await self.client('Alpha');b,q=await self.client('Beta')
        self.world.set_block(2,64,0,self.module.recipes.metadata['station_state'])
        for c in (a,b):
            w=PacketWriter().write_varint(0);write_position(w,(2,64,0))
            w.write_varint(1).write_float(.5).write_float(.5).write_float(.5).write_bool(False).write_bool(False).write_varint(1)
            await c.send(UseItemOn.ID,w.getvalue());await c.barrier()
        first=self.module._sessions[p];second=self.module._sessions[q]
        self.assertIsNot(first.grid,second.grid)
        await self.inventory.give(p,self.inventory.item('oak_planks',3));await self.inventory.give(p,self.inventory.item('stick',2))
        recipe=self.module.recipes.by_name('wooden_pickaxe')
        w=PacketWriter().write_varint(first.window).write_varint(recipe.index).write_bool(False)
        await a.send(CraftRecipeRequest.ID,w.getvalue());await a.barrier()
        await self.click(a,p,0);self.assertEqual(self.inventory.inventories[p].cursor,self.inventory.item('wooden_pickaxe'))
        self.assertIsNone(second.result);self.assertFalse(any(second.grid))
        await a.send(CloseContainer.ID,PacketWriter().write_varint(first.window).getvalue());await a.barrier()
        await self.module.open(p);new=self.module._sessions[p]
        self.assertNotEqual(first.window,new.window);await self.click(a,p,0,window=first.window,state=first.state)
        self.assertIs(self.module._sessions[p],new);self.assertIsNone(new.result)
    async def test_tcp_uninstall_clears_book_and_returns_workbench_items(self):
        c,p=await self.client('Removal');await self.module.open(p);session=self.module._sessions[p]
        session.grid[0]=self.inventory.item('oak_log',4);session.version+=1;await self.module.sync(p,force=True);await c.barrier()
        start=len(c.packets);await self.handle.aclose();await c.barrier()
        clears=[body for name,body in c.packets[start:] if name=='recipe_book_add']
        self.assertIn(b'\x00\x01',clears)
        self.assertIn(self.inventory.item('oak_log',4),self.inventory.inventories[p].slots)
