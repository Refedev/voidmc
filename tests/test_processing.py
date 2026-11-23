import asyncio
import unittest
from unittest.mock import patch

from mcserver import (Server,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent,
    FurnaceBurnEvent,FurnaceSmeltEvent,FurnaceCookedEvent,ContainerClickEvent,BlocksChangedEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.processing import ProcessingModule
from mcserver.protocol.packets.gameplay import ContainerClick,UseItemOn
from mcserver.protocol.packets.processing import WindowProperty
from mcserver.protocol.state import State
from test_survival import Clock,Writer


class ProcessingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.containers=ContainerModule(self.inventory);self.server.install(self.containers)
        self.crafting=CraftingModule(self.inventory);self.server.install(self.crafting)
        self.clock=Clock();self.processing=ProcessingModule(self.inventory,auto_tick=False,clock=self.clock)
        self.handle=self.server.install(self.processing);self.player=await self.make_player('Player')
        self.inv=self.inventory.inventories[self.player];self.machine=self.processing.create()
    async def asyncTearDown(self):
        await self.server.shutdown();self.assertFalse(self.processing.queue.slots)
        self.assertFalse(self.processing.queue.pending);self.assertFalse(self.processing._sessions)
    async def make_player(self,name):
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username=name;c.uuid=offline_uuid(name);c.entity_id=self.server.next_entity_id()
        h=c.play;h.instance=self.world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5;h.on_ground=True
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.world.players.add(h.player);await self.server.events.emit(PlayerJoinEvent(h.player));return h.player
    def item(self,name,count=1):return self.inventory.item(name,count)
    async def setup_recipe(self,source='raw_iron',count=2,power='coal',fuel_count=1,machine=None):
        machine=self.machine if machine is None else machine
        await self.processing.set_item(machine,0,self.item(source,count))
        await self.processing.set_item(machine,1,self.item(power,fuel_count))
    async def at_tick(self,tick):
        self.clock.now=self.processing.origin+tick*.05;await self.processing.queue.step()
        self.assertIsNone(self.processing.queue.error)
    async def click(self,slot,button=0,mode=0,player=None,window=None,state=None):
        player=self.player if player is None else player;session=self.processing._sessions[player]
        packet=ContainerClick(session.window if window is None else window,session.state if state is None else state,slot,button,mode)
        await self.server.events.emit(PacketReceiveEvent(player.connection,packet))
    async def test_empty_machine_has_no_worker_or_deadline_but_counts_against_capacity(self):
        self.assertFalse(self.processing.queue.pending);self.assertIsNone(self.processing.queue.worker)
        self.assertEqual(len(self.processing.queue.slots),1)
        self.processing.max_containers=1
        with self.assertRaises(MemoryError):self.processing.create()
        self.processing.remove(self.machine);self.assertFalse(self.processing.queue.slots)
        self.processing.create()
    async def test_timed_cooking_spends_one_fuel_and_one_input_at_native_deadline(self):
        await self.setup_recipe();await self.at_tick(0)
        self.assertEqual(self.machine.items[:2],(self.item('raw_iron',2),self.item('coal')))
        await self.at_tick(1);self.assertIsNone(self.machine.items[1]);self.assertEqual(self.machine.state.progress,1)
        await self.at_tick(199);self.assertIsNone(self.machine.items[2])
        await self.at_tick(200);self.assertEqual(self.machine.items,(self.item('raw_iron'),None,self.item('iron_ingot')))
        self.assertEqual(sum(self.machine.used_recipes.values()),1)
    async def test_one_coal_cooks_eight_items_and_remaining_energy_still_expires(self):
        await self.setup_recipe(count=8);await self.at_tick(1600)
        self.assertEqual(self.machine.items,(None,None,self.item('iron_ingot',8)))
        self.assertEqual(self.machine.state.burn,1);await self.at_tick(1601)
        self.assertEqual(self.machine.state.burn,0);self.assertFalse(self.processing.queue.pending)
    async def test_blast_and_smoker_cook_faster_with_half_duration_fuel(self):
        for kind,source,result in (('blast_furnace','raw_iron','iron_ingot'),('smoker','beef','cooked_beef')):
            started=self.processing._now_tick()
            machine=self.processing.create(kind);await self.setup_recipe(source,1,machine=machine)
            await self.at_tick(started+100);self.assertEqual(machine.items[2],self.item(result))
            self.assertEqual(machine.state.burn_total,800)
    async def test_full_output_does_not_ignite_or_consume_fuel(self):
        await self.setup_recipe();await self.processing.set_item(self.machine,2,self.item('iron_ingot',64))
        await self.at_tick(2000)
        self.assertEqual(self.machine.items[1],self.item('coal'));self.assertFalse(self.processing.queue.pending)
        await self.processing.set_item(self.machine,2,None);await self.at_tick(2001)
        self.assertIsNone(self.machine.items[1]);self.assertEqual(self.machine.state.burn_total,1600)
    async def test_burning_machine_keeps_using_energy_when_input_is_removed(self):
        await self.setup_recipe();await self.at_tick(100)
        await self.processing.set_item(self.machine,0,None);self.assertEqual(self.machine.state.progress,0)
        await self.at_tick(1601);self.assertEqual(self.machine.state.burn,0)
        self.assertFalse(self.processing.queue.pending)
    async def test_same_item_count_growth_keeps_progress_but_different_input_resets_it(self):
        await self.setup_recipe();await self.at_tick(100);await self.processing.advance(self.machine)
        self.assertEqual(self.machine.state.progress,100)
        await self.processing.set_item(self.machine,0,self.item('raw_iron',5));self.assertEqual(self.machine.state.progress,100)
        await self.processing.set_item(self.machine,0,self.item('raw_gold'))
        self.assertEqual(self.machine.state.progress,0)
    async def test_wet_sponge_uses_lava_bucket_remainder_as_water_bucket(self):
        await self.setup_recipe('wet_sponge',1,'lava_bucket');await self.at_tick(200)
        self.assertEqual(self.machine.items,(None,self.item('water_bucket'),self.item('sponge')))
    async def test_viewer_receives_native_properties_and_three_slot_content_layout(self):
        packets=[];original=Connection.send
        async def send(connection,packet):packets.append(packet);await original(connection,packet)
        with patch.object(Connection,'send',send):await self.processing.open(self.player,self.machine)
        props=[(packet.property,packet.value) for packet in packets if isinstance(packet,WindowProperty)]
        self.assertEqual(props,[(0,0),(1,0),(2,0),(3,0)])
        await self.setup_recipe();await self.at_tick(5)
        self.assertEqual(self.processing._sessions[self.player].properties,(1596,1600,5,200))
    async def test_output_rejects_insertion_and_fuel_rejects_nonfuel_and_stacked_bucket(self):
        await self.processing.open(self.player,self.machine);self.inv.cursor=self.item('apple')
        await self.click(2);self.assertIsNone(self.machine.items[2]);self.assertEqual(self.inv.cursor,self.item('apple'))
        await self.click(1);self.assertIsNone(self.machine.items[1])
        self.inv.cursor=self.item('bucket',2);await self.click(1)
        self.assertEqual(self.machine.items[1],self.item('bucket'));self.assertEqual(self.inv.cursor,self.item('bucket'))
    async def test_input_accepts_unsmeltable_items_without_starting_a_worker(self):
        await self.processing.open(self.player,self.machine);self.inv.cursor=self.item('apple',3)
        await self.click(0);self.assertEqual(self.machine.items[0],self.item('apple',3))

    async def test_empty_block_cache_reuses_capacity_without_evicting_explicit_handles(self):
        self.processing.max_containers=2
        block=self.processing.data.by_name['furnace']
        for x in (2,3):self.world.set_block(x,64,0,block.default)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,UseItemOn(0,(2,64,0),1,(.5,.5,.5),False,False,1)))
        old=self.processing._sessions[self.player].container
        await self.processing.close_player(self.player)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,UseItemOn(0,(3,64,0),1,(.5,.5,.5),False,False,2)))
        self.assertNotIn(old,self.processing._containers);self.assertIn(self.machine,self.processing._containers)
        self.assertEqual(len(self.processing._containers),2)
        self.assertEqual(self.processing._sessions[self.player].container.anchor,(self.world,3,64,0))

    async def test_block_cache_capacity_never_evicts_contents_or_recipe_credit(self):
        self.processing.max_containers=2;block=self.processing.data.by_name['furnace']
        for x in (2,3):self.world.set_block(x,64,0,block.default)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,UseItemOn(0,(2,64,0),1,(.5,.5,.5),False,False,1)))
        old=self.processing._sessions[self.player].container
        await self.processing.set_item(old,0,self.item('raw_iron'));await self.processing.close_player(self.player)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,UseItemOn(0,(3,64,0),1,(.5,.5,.5),False,False,2)))
        self.assertFalse(self.processing._sessions);self.assertIn(old,self.processing._containers)
        await self.processing.set_item(old,0,None);old.used_recipes[0]=1
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,UseItemOn(0,(3,64,0),1,(.5,.5,.5),False,False,3)))
        self.assertFalse(self.processing._sessions);self.assertIn(old,self.processing._containers)
        self.assertFalse(self.processing.queue.pending)
    async def test_shift_output_moves_to_player_inventory_and_preserves_earned_recipe_counts(self):
        await self.setup_recipe();await self.at_tick(200);await self.processing.open(self.player,self.machine)
        await self.click(2,mode=1)
        self.assertIsNone(self.machine.items[2]);self.assertEqual(self.inv.slots[44],self.item('iron_ingot'))
        self.assertEqual(sum(self.machine.used_recipes.values()),1)
    async def test_shared_output_take_cannot_duplicate_between_two_viewers(self):
        await self.setup_recipe(count=1);await self.at_tick(200)
        other=await self.make_player('Other');await self.processing.open(self.player,self.machine);await self.processing.open(other,self.machine)
        entered=asyncio.Event();release=asyncio.Event()
        async def hook(event):
            if event.player is self.player:entered.set();await release.wait()
        self.server.events.on(ContainerClickEvent,hook)
        task=asyncio.create_task(self.click(2));await entered.wait();await self.click(2,player=other)
        release.set();await task
        self.assertIsNone(self.inv.cursor);self.assertEqual(self.inventory.inventories[other].cursor,self.item('iron_ingot'))
        self.assertIsNone(self.machine.items[2])
    async def test_burn_cancellation_pauses_without_consuming_and_resume_retries(self):
        remove=self.server.events.on(FurnaceBurnEvent,lambda event:setattr(event,'cancelled',True))
        await self.setup_recipe();await self.at_tick(1)
        self.assertTrue(self.machine.paused);self.assertEqual(self.machine.items[1],self.item('coal'))
        self.assertFalse(self.processing.queue.pending);remove();self.processing.resume(self.machine)
        await self.at_tick(2);self.assertIsNone(self.machine.items[1])
    async def test_smelt_cancellation_keeps_input_and_resets_progress_after_burning(self):
        self.server.events.on(FurnaceSmeltEvent,lambda event:setattr(event,'cancelled',True))
        await self.setup_recipe();await self.at_tick(200)
        self.assertEqual(self.machine.items[0],self.item('raw_iron',2));self.assertIsNone(self.machine.items[2])
        self.assertEqual((self.machine.state.burn,self.machine.state.progress),(1401,0))
    async def test_changed_input_inside_smelt_hook_aborts_the_old_output(self):
        async def hook(event):await self.processing.set_item(self.machine,0,self.item('raw_gold'))
        self.server.events.on(FurnaceSmeltEvent,hook)
        await self.setup_recipe();await self.at_tick(200)
        self.assertEqual(self.machine.items[0],self.item('raw_gold'));self.assertIsNone(self.machine.items[2])
        self.assertFalse(self.machine.busy)
    async def test_custom_fuel_duration_survives_a_same_tick_smelt_hook(self):
        self.machine=self.processing.create('blast_furnace')
        self.server.events.on(FurnaceBurnEvent,lambda event:setattr(event,'ticks',80 if event.fuel.count==1 else 33))
        self.server.events.on(FurnaceSmeltEvent,lambda event:None)
        await self.setup_recipe(fuel_count=4)
        await self.at_tick(100);self.assertEqual(self.machine.items[2],self.item('iron_ingot'))
        self.assertEqual((self.machine.state.burn_total,self.machine.state.burn),(80,80))
    async def test_removal_inside_burn_hook_cannot_consume_or_deadlock(self):
        self.server.events.on(FurnaceBurnEvent,lambda event:self.handle.aclose())
        await self.setup_recipe();await asyncio.wait_for(self.at_tick(1),1.)
        self.assertEqual(self.machine.items[1],self.item('coal'));self.assertFalse(self.processing.queue.slots)
    async def test_removal_inside_initial_property_send_does_not_wait_for_own_screen_lock(self):
        original=Connection.send;removed=False
        async def send(connection,packet):
            nonlocal removed
            if isinstance(packet,WindowProperty) and not removed:
                removed=True;await self.handle.aclose()
            await original(connection,packet)
        with patch.object(Connection,'send',send):await asyncio.wait_for(self.processing.open(self.player,self.machine),1.)
        self.assertTrue(self.player.connection.closing);self.assertFalse(self.processing._sessions)
    async def test_work_budget_bounds_a_late_furnace_callback(self):
        self.processing.max_steps=2;await self.setup_recipe(count=64,fuel_count=64)
        await self.at_tick(20000)
        self.assertLessEqual(sum(self.machine.used_recipes.values()),2)
        self.assertTrue(self.processing.queue.pending);self.assertLess(self.machine.state.tick,20000)
    async def test_opening_other_screens_closes_old_claim_and_stale_window_is_rejected(self):
        await self.processing.open(self.player,self.machine);old=self.processing._sessions[self.player].window
        await self.crafting.open(self.player);self.assertNotIn(self.player,self.processing._sessions)
        box=self.containers.create(1);await self.containers.open(self.player,box)
        self.inv.cursor=self.item('apple');packet=ContainerClick(old,0,0,0,0)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,packet))
        self.assertIsNone(self.machine.items[0]);self.assertFalse(any(box.items))
    async def test_native_block_open_and_lit_state_use_the_authoritative_block_store(self):
        pos=(2,64,0);block=self.processing.data.by_name['furnace'];self.world.set_block(*pos,block.state(lit=False,facing='north'))
        packet=UseItemOn(0,pos,1,(.5,.5,.5),False,False,1)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,packet))
        machine=self.processing._sessions[self.player].container
        await self.setup_recipe(count=1,machine=machine);await self.at_tick(1)
        self.assertIs(block.properties(self.world.get_block(*pos))['lit'],True)
        await self.at_tick(1601)
        self.assertIs(block.properties(self.world.get_block(*pos))['lit'],False)
    async def test_raw_block_replacement_keeps_bounded_custody_of_contents_and_recipe_counts(self):
        pos=(2,64,0);block=self.processing.data.by_name['furnace'];state=block.state(lit=False,facing='north')
        self.world.set_block(*pos,state);self.machine.anchor=(self.world,*pos);self.machine.block_name='furnace'
        self.processing._blocks[self.machine.anchor]=self.machine;self.processing._refresh_watchers()
        await self.setup_recipe(count=1);await self.at_tick(200)
        self.world.set_block(*pos,0);await self.server.events.emit(BlocksChangedEvent(self.world,((pos,state,0),)))
        self.assertTrue(self.machine.retired);self.assertEqual(self.machine.items[2],self.item('iron_ingot'))
        self.assertEqual(sum(self.machine.used_recipes.values()),1);self.assertFalse(self.processing.queue.pending)


class PassiveProcessingTests(unittest.TestCase):
    def test_empty_furnace_can_be_created_before_an_event_loop_starts(self):
        server=Server();inventory=PlayerInventoryModule();server.install(inventory)
        processing=ProcessingModule(inventory);server.install(processing);machine=processing.create()
        self.assertFalse(processing.queue.pending);self.assertIsNone(processing.queue.worker)
        processing.remove(machine);asyncio.run(server.shutdown())
