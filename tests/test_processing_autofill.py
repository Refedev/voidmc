import asyncio
from collections import Counter
import unittest
from unittest.mock import patch

from mcserver import Server,PlatformGenerator,PlayerJoinEvent,FurnaceBurnEvent,InventoryChangeEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.processing_autofill import autofill
from mcserver.protocol.packets.crafting import CraftRecipeRequest,CraftRecipeGhost
from mcserver.protocol.state import State
from test_survival import Clock,Writer


class ProcessingAutofillTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=16),game_mode=0)
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.clock=Clock();self.processing=ProcessingModule(self.inventory,auto_tick=False,clock=self.clock,block_access=False)
        self.handle=self.server.install(self.processing)
        connection=Connection(self.server,asyncio.StreamReader(),Writer());connection.set_state(State.PLAY)
        connection.username='Cook';connection.uuid=offline_uuid('Cook');connection.entity_id=self.server.next_entity_id()
        handler=connection.play;handler.instance=self.world;handler.joined=True;handler.player.game_mode=0
        handler.x,handler.y,handler.z=.5,64.,.5;handler.on_ground=True
        handler.tracker.update(0,0,1);handler._confirmed_center=(0,0);handler._confirmed_radius=1
        self.player=handler.player;self.world.players.add(self.player)
        await self.server.events.emit(PlayerJoinEvent(self.player));self.inv=self.inventory.inventories[self.player]
        self.machine=self.processing.create();await self.processing.open(self.player,self.machine)
        self.packets=[];original=Connection.send
        async def send(connection,packet):
            self.packets.append(packet);await original(connection,packet)
        self.writer_patch=patch.object(Connection,'send',send);self.writer_patch.start()
    async def asyncTearDown(self):
        self.writer_patch.stop();await self.server.shutdown()
    def item(self,name,count=1,**kwargs):return self.inventory.item(name,count,**kwargs)
    def put(self,slot,item):self.inv.slots[slot]=item;self.inv.bump()
    def recipe(self,name='iron_ingot_from_smelting_raw_iron'):
        return self.processing.processing.by_name(name)
    def totals(self):
        result=Counter()
        for item in (*self.machine.items,*self.inv.slots,self.inv.cursor):
            if item:result[item.item_id,item.components]+=item.count
        return result
    async def request(self,name='iron_ingot_from_smelting_raw_iron',*,all=False,window=None,index=None,session=None):
        session=self.processing._sessions[self.player] if session is None else session
        identity=self.recipe(name).index+self.processing.processing.metadata['display_offset'] if index is None else index
        packet=CraftRecipeRequest(session.window if window is None else window,identity,all)
        await autofill(self.processing,self.player,session,packet)
    def ghosts(self):return [p for p in self.packets if isinstance(p,CraftRecipeGhost)]

    async def test_revocation_while_advancing_prevents_fill_and_ghost(self):
        name = 'iron_ingot_from_smelting_raw_iron'
        book = self.processing.book
        self.put(9, self.item('raw_iron', 3))
        original = self.processing.advance
        async def revoke(machine):
            await original(machine)
            await book.take(self.player, name)
        with patch.object(self.processing, 'advance', revoke):
            await self.request()
        await self.request()
        self.assertFalse(self.ghosts())
        self.assertIsNone(self.machine.items[0])
        self.assertEqual(self.inv.slots[9], self.item('raw_iron', 3))
        await book.give(self.player, name)
        await self.request()
        self.assertEqual(self.machine.items[0], self.item('raw_iron'))

    async def test_fill_and_increment_use_one_canonical_input_without_spending_fuel(self):
        self.put(9,self.item('raw_iron',5));await self.processing.set_item(self.machine,1,self.item('coal',2))
        before=self.totals();await self.request();self.assertEqual(self.machine.items[0],self.item('raw_iron'))
        await self.request();self.assertEqual(self.machine.items[0],self.item('raw_iron',2))
        self.assertEqual(self.machine.items[1],self.item('coal',2));self.assertEqual(self.totals(),before)
        self.assertEqual(self.machine.state.total,200)

    async def test_make_all_caps_input_and_preserves_cursor_offhand_and_equipment(self):
        self.put(9,self.item('raw_iron',64));self.put(36,self.item('raw_iron',15))
        self.put(45,self.item('raw_iron',30));self.put(5,self.item('iron_helmet'));self.inv.cursor=self.item('raw_iron',4)
        before=self.totals();await self.request(all=True)
        self.assertEqual(self.machine.items[0],self.item('raw_iron',64));self.assertEqual(self.inv.slots[45],self.item('raw_iron',30))
        self.assertEqual(self.inv.cursor,self.item('raw_iron',4));self.assertEqual(self.inv.slots[5],self.item('iron_helmet'))
        self.assertEqual(self.totals(),before)

    async def test_full_matching_input_is_noop_and_keeps_output_in_place(self):
        await self.processing.set_item(self.machine,0,self.item('raw_iron',64))
        await self.processing.set_item(self.machine,2,self.item('iron_ingot',3))
        before=self.machine.items;await self.request(all=True)
        self.assertEqual(self.machine.items,before);self.assertFalse(self.ghosts())

    async def test_native_autofill_returns_output_to_player_and_retains_recipe_credit(self):
        self.put(9,self.item('raw_iron',3));await self.processing.set_item(self.machine,2,self.item('iron_ingot',2))
        self.machine.used_recipes[self.recipe().index]=2;before=self.totals()
        await self.request();self.assertIsNone(self.machine.items[2])
        self.assertEqual(self.machine.used_recipes,{self.recipe().index:2});self.assertEqual(self.totals(),before)
        self.assertIn(self.item('iron_ingot',2),self.inv.slots[9:45])

    async def test_missing_materials_return_input_output_then_native_ghost(self):
        await self.processing.set_item(self.machine,0,self.item('raw_gold',3))
        await self.processing.set_item(self.machine,2,self.item('gold_ingot',2));before=self.totals()
        await self.request();self.assertEqual(self.machine.items,(None,None,None));self.assertEqual(self.totals(),before)
        ghosts=self.ghosts();self.assertEqual(len(ghosts),1)
        self.assertEqual(ghosts[0].display,self.processing.processing.displays.get(self.recipe().index))

    async def test_full_inventory_refuses_return_atomically_even_if_consumption_would_free_a_slot(self):
        for slot in range(9,45):self.put(slot,self.item('stone',64))
        self.put(9,self.item('raw_iron'));await self.processing.set_item(self.machine,0,self.item('raw_gold'))
        before=(self.machine.items,tuple(self.inv.slots));await self.request()
        self.assertEqual((self.machine.items,tuple(self.inv.slots)),before);self.assertFalse(self.ghosts())

    async def test_full_inventory_cannot_overflow_output_return(self):
        for slot in range(9,45):self.put(slot,self.item('stone',64))
        self.put(9,self.item('raw_iron',64));await self.processing.set_item(self.machine,2,self.item('iron_ingot'))
        before=(self.machine.items,tuple(self.inv.slots));await self.request()
        self.assertEqual((self.machine.items,tuple(self.inv.slots)),before)

    async def test_component_patched_material_is_never_silently_stripped(self):
        patched=self.item('oak_log',3,block_state={'axis':'x'});self.put(9,patched)
        before=self.totals();await self.request('charcoal',all=True)
        self.assertIsNone(self.machine.items[0]);self.assertEqual(self.inv.slots[9],patched);self.assertEqual(self.totals(),before)
        self.assertEqual(len(self.ghosts()),1)
        await self.processing.set_item(self.machine,0,patched);self.packets.clear()
        await self.request('charcoal');self.assertEqual(self.machine.items[0],patched);self.assertFalse(self.ghosts())

    async def test_fuel_and_offhand_do_not_supply_materials(self):
        await self.processing.set_item(self.machine,1,self.item('oak_log',4));self.put(45,self.item('oak_log',2))
        before=self.totals();await self.request('charcoal',all=True)
        self.assertIsNone(self.machine.items[0]);self.assertEqual(self.machine.items[1],self.item('oak_log',4))
        self.assertEqual(self.totals(),before);self.assertEqual(len(self.ghosts()),1)

    async def test_invalid_recipe_kind_id_and_stale_window_do_not_modify_materials(self):
        self.put(9,self.item('raw_iron',4));before=self.totals()
        for args in ({'index':-1},{'index':999999},{'index':0},{'window':999}):await self.request(**args)
        await self.request('iron_ingot_from_blasting_raw_iron')
        self.assertIsNone(self.machine.items[0]);self.assertEqual(self.totals(),before);self.assertFalse(self.ghosts())

    async def test_smoker_and_blast_use_their_own_recipe_families(self):
        for kind,name,ingredient in (('blast_furnace','iron_ingot_from_blasting_raw_iron','raw_iron'),
                                      ('smoker','cooked_beef_from_smoking','beef')):
            self.machine=self.processing.create(kind);await self.processing.open(self.player,self.machine)
            self.put(9,self.item(ingredient,3));await self.request(name,all=True)
            self.assertEqual(self.machine.items[0],self.item(ingredient,3));self.assertEqual(self.machine.state.total,100)

    async def test_replaced_session_cannot_fill_a_new_screen(self):
        old=self.processing._sessions[self.player];self.put(9,self.item('raw_iron',4))
        other=self.processing.create();await self.processing.open(self.player,other)
        await self.request(session=old);self.assertIsNone(self.machine.items[0]);self.assertIsNone(other.items[0])
        self.assertEqual(self.inv.slots[9],self.item('raw_iron',4))

    async def test_async_burn_hook_switching_screen_aborts_autofill(self):
        await self.processing.set_item(self.machine,0,self.item('raw_iron'))
        await self.processing.set_item(self.machine,1,self.item('coal'));self.put(9,self.item('raw_iron',3))
        other=self.processing.create()
        async def switch(event):await self.processing.open(self.player,other)
        self.server.events.on(FurnaceBurnEvent,switch);self.clock.now=self.processing.origin+.05
        await self.request();self.assertIsNone(other.items[0]);self.assertEqual(self.inv.slots[9],self.item('raw_iron',3))

    async def test_busy_machine_does_not_accept_a_second_material_transaction(self):
        self.put(9,self.item('raw_iron',3));self.machine.busy=True
        try:await self.request()
        finally:self.machine.busy=False
        self.assertIsNone(self.machine.items[0]);self.assertEqual(self.inv.slots[9],self.item('raw_iron',3))

    async def test_ghost_is_not_sent_after_inventory_observer_closes_screen(self):
        await self.processing.set_item(self.machine,0,self.item('raw_gold'))
        async def close(event):await self.processing.close_player(self.player)
        self.server.events.on(InventoryChangeEvent,close)
        await self.request();self.assertFalse(self.ghosts());self.assertNotIn(self.player,self.processing._sessions)

    async def test_reentrant_module_removal_from_ghost_writer_does_not_deadlock(self):
        original=Connection.send
        async def send(connection,packet):
            if isinstance(packet,CraftRecipeGhost):await self.handle.aclose()
            else:await original(connection,packet)
        with patch.object(Connection,'send',send):await asyncio.wait_for(self.request(),1)
        self.assertFalse(self.processing._active);self.assertTrue(self.player.connection.closing)
