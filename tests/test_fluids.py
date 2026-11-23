import asyncio
import random
import unittest
from unittest.mock import patch

from mcserver import (Server,ServerConfig,PlatformGenerator,FluidFlowEvent,BlocksChangedEvent,
    BlockInteractEvent,PlayerJoinEvent,PacketReceiveEvent,CommandEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.protocol.state import State
from mcserver.protocol.packets.gameplay import UseItem,ItemStack,BlockAck,read_position
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.world.water import WaterRules,_wall_open
from test_survival import Clock,Writer
from test_visibility import RecordingClient


class WaterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(block_store_chunks=128))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=64))
        self.clock=Clock();self.water=WaterFlowModule(auto_tick=False,clock=self.clock,work_ms=100)
        self.handle=self.server.install(self.water);self.data=self.water.rules.data
    async def asyncTearDown(self):await self.server.shutdown()
    def state(self,name,**props):return self.data.by_name[name].state(**props)
    def put(self,pos,name='water',**props):
        state=self.state(name,**props);self.world.set_block(*pos,state,fluid=self.water.rules.basic.fluid(state));return state
    def level(self,pos):return self.water.rules.level(self.world.get_block(*pos))
    async def step(self,count=1):
        for _ in range(count):self.clock.advance(.251);await self.water.tick()
    async def settle(self,limit=2000):
        for _ in range(limit):
            if not self.water.pending_count:return
            self.assertIsNone(self.water.paused_reason)
            await self.step()
        self.fail('water failed to settle within bounded test steps')
    async def test_source_spreads_seven_levels_then_becomes_idle(self):
        source=self.put((0,64,0));self.water.wake(self.world,(0,64,0));await self.settle()
        self.assertEqual(self.world.get_block(0,64,0),source)
        for x in range(-9,10):
            for z in range(-9,10):
                distance=abs(x)+abs(z)
                self.assertEqual(self.level((x,64,z)),distance if distance<=7 else None,(x,z))
        self.assertFalse(self.water._heap);self.assertFalse(self.water._tickets);self.assertIsNone(self.water._worker)
    async def test_removing_the_source_retracts_all_flow(self):
        self.put((0,64,0));self.water.wake(self.world,(0,64,0));await self.settle()
        await self.water.set_block(self.world,(0,64,0),0);await self.settle()
        for x in range(-8,9):
            for z in range(-8,9):self.assertIsNone(self.level((x,64,z)))
        self.assertFalse(self.water._tickets)
    async def test_waterfall_stays_vertical_then_spreads_at_the_floor(self):
        self.put((0,68,0));self.water.wake(self.world,(0,68,0));await self.settle()
        self.assertEqual(self.level((0,68,0)),0)
        for y in range(64,68):
            self.assertEqual(self.level((0,y,0)),8)
            self.assertIsNone(self.level((1,y,0)) if y>64 else None)
        for x in range(1,8):self.assertEqual(self.level((x,64,0)),x)
    async def test_nearest_downhill_route_is_preferred(self):
        # Raised stone floor, one outlet to the east within slope-search range.
        for x in range(-6,7):
            for z in range(-6,7):self.put((x,65,z),'stone')
        self.world.set_block(3,65,0,0);self.put((0,66,0));self.water.wake(self.world,(0,66,0));await self.step()
        self.assertEqual(self.level((1,66,0)),1)
        for pos in ((-1,66,0),(0,66,1),(0,66,-1)):self.assertIsNone(self.level(pos))
        await self.settle();self.assertEqual(self.level((3,65,0)),8)
    async def test_two_sources_form_a_source_only_with_support(self):
        for x in (0,2):self.put((x,64,0))
        self.put((1,64,0),level=1);self.water.wake(self.world,(1,64,0));await self.step()
        self.assertEqual(self.level((1,64,0)),0)
        self.water.rules.source_conversion=False
        self.put((1,64,0),level=1);self.water.wake(self.world,(1,64,0));await self.step(2)
        self.assertEqual(self.level((1,64,0)),1)
        other=self.server.create_instance('floating');water=self.state('water')
        for x in (0,2):other.set_block(x,66,0,water,fluid=True)
        other.set_block(1,66,0,self.state('water',level=1),fluid=True)
        rules=WaterRules();plan=rules.plan(other,(1,66,0))
        self.assertNotEqual(plan.changes.get((1,66,0)),water)
    async def test_wall_and_opposite_slab_faces_block_flow(self):
        stone=self.state('stone');air=0
        self.assertFalse(_wall_open(stone,air,5));self.assertFalse(_wall_open(air,stone,5))
        lower=self.state('oak_slab',type='bottom');upper=self.state('oak_slab',type='top')
        self.assertFalse(_wall_open(lower,upper,5));self.assertTrue(_wall_open(lower,lower,5))
        self.put((0,64,0));self.put((1,64,0),'stone');self.water.wake(self.world,(0,64,0));await self.step()
        self.assertIsNone(self.level((1,64,0)))
    async def test_existing_waterlogged_blocks_emit_but_keep_their_block(self):
        state=self.put((0,64,0),'oak_slab',type='bottom',waterlogged=True)
        self.water.wake(self.world,(0,64,0));await self.settle()
        self.assertEqual(self.world.get_block(0,64,0),state);self.assertEqual(self.level((1,64,0)),1)
        self.assertEqual(self.data.block(self.world.get_block(0,64,0)).name,'oak_slab')
    async def test_source_and_flow_changes_preserve_section_fluid_count(self):
        self.put((15,64,-1));self.water.wake(self.world,(15,64,-1));await self.settle()
        for key,chunk in self.world._modified.items():
            reader=PacketReader(self.world.encoder.encode_chunk(chunk))
            for index in range(self.world.encoder.section_count):
                nonair,fluid=reader.read_short(),reader.read_short()
                section=chunk._sections.get(index)
                self.assertEqual(fluid,sum(bool(section.value(i)&1) for i in range(4096)) if section else 0)
                for size,indirect in ((4096,8),(64,3)):
                    bits=reader.read_ubyte()
                    if bits==0:reader.read_varint();continue
                    if bits<=indirect:
                        for _ in range(reader.read_varint()):reader.read_varint()
                    per_long=64//bits;reader.read_bytes(((size+per_long-1)//per_long)*8)
            self.assertEqual(reader.remaining(),0)
        self.assertGreater(self.world.modified_chunk_count,1)
    async def test_cancellable_and_stale_flow_hooks_do_not_commit(self):
        source=self.put((0,64,0));self.water.wake(self.world,(0,64,0))
        remove=self.server.events.on(FluidFlowEvent,lambda e:setattr(e,'cancelled',True))
        await self.step();remove();self.assertIsNone(self.level((1,64,0)));self.assertFalse(self.water._tickets)
        async def change(event):await asyncio.sleep(0);self.world.set_block(0,64,0,1)
        remove=self.server.events.on(FluidFlowEvent,change);self.water.wake(self.world,(0,64,0));await self.step()
        remove();self.assertEqual(self.world.get_block(0,64,0),1);self.assertIsNone(self.level((1,64,0)))
        self.assertFalse(self.water._tickets)
    async def test_flow_hook_removal_cannot_commit_a_stale_plan(self):
        self.put((0,64,0));self.water.wake(self.world,(0,64,0))
        self.server.events.on(FluidFlowEvent,lambda e:self.handle.aclose());await self.step()
        self.assertIsNone(self.level((1,64,0)));self.assertFalse(self.water._heap);self.assertFalse(self.water._tickets)
    async def test_shared_queue_reservations_deduplicate_and_release(self):
        self.water.max_pending=64;key=(self.world,0,64,0)
        first=self.water._reserve((key,));second=self.water._reserve((key,))
        self.assertEqual(len(self.water._tickets),1);self.assertEqual(self.water.reserved_count,2)
        first.commit();second.abort();self.assertEqual(self.water.pending_count,1);self.assertEqual(self.water.reserved_count,0)
        with self.assertRaises(MemoryError):self.water._reserve((self.world,x,64,0) for x in range(100))
        self.assertEqual(len(self.water._tickets),1);await self.step();self.assertFalse(self.water._tickets)
    async def test_modified_chunk_budget_pauses_without_losing_the_frontier(self):
        world=self.server.create_instance('limited')
        # First source owns chunk (0,0); descending into its own chunk works.
        world.set_block(15,64,0,self.state('water'),fluid=True)
        original=self.server.cfg.block_store_chunks;self.server.cfg.block_store_chunks=1
        self.water.wake(world,(15,64,0))
        # Add a support floor: every side direction includes another chunk.
        world.set_block(15,63,0,1)
        await self.step();self.assertIsNotNone(self.water.paused_reason)
        self.assertEqual(self.water.pending_count,1);self.assertEqual(len(self.water._heap),1)
        self.assertEqual(self.water.reserved_count,0);self.assertEqual(world.get_block(16,64,0),0)
        self.server.cfg.block_store_chunks=original;self.water.resume();await self.settle()
        self.assertIsNone(self.water.paused_reason);self.assertFalse(self.water._tickets)
    async def test_atomic_player_effect_is_released_when_block_action_aborts(self):
        inventory=PlayerInventoryModule();self.server.install(inventory)
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Builder';c.uuid=offline_uuid('Builder');c.entity_id=self.server.next_entity_id()
        c.play.instance=self.world;c.play.joined=True
        event=BlockInteractEvent(c.play.player,(0,64,0),'bucket_empty',(((0,64,0),0,self.state('water')),))
        await self.server.events.emit(event);self.assertEqual(self.water.reserved_count,1)
        self.assertEqual(len(event.effects),1);event.effects[0].abort();self.assertFalse(self.water._tickets)
    async def test_automatic_worker_finishes_and_does_not_poll_when_settled(self):
        await self.handle.aclose();water=WaterFlowModule(auto_tick=True,step_delay=.001,work_ms=100)
        handle=self.server.install(water);self.put((0,64,0));water.wake(self.world,(0,64,0));worker=water._worker
        self.assertIsNotNone(worker);await asyncio.wait_for(worker,5.)
        self.assertIsNone(water._worker);self.assertFalse(water._pending);self.assertFalse(water._tickets)
        tasks=set(asyncio.all_tasks());await asyncio.sleep(.025);self.assertEqual(tasks,set(asyncio.all_tasks()))
        await handle.aclose()
    async def test_queue_budget_is_reserved_before_a_player_block_commit(self):
        self.water.max_pending=64
        # Prepared effects hold capacity, even before any item/world commit.
        reservation=self.water._reserve((self.world,x,64,0) for x in range(64))
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.play.instance=self.world;c.play.joined=True
        position=(100,64,0);event=BlockInteractEvent(c.play.player,position,'bucket_empty',((position,0,self.state('water')),))
        await self.server.events.emit(event);self.assertTrue(event.cancelled)
        self.assertEqual(self.world.get_block(*position),0);self.assertEqual(self.water.reserved_count,64)
        reservation.abort();self.assertFalse(self.water._tickets)
    async def test_reentrant_auto_worker_removal_from_flow_hook_finishes(self):
        self.water.auto_tick=True;self.water.step_delay=.001
        self.server.events.on(FluidFlowEvent,lambda e:self.handle.aclose())
        self.put((0,64,0));self.water.wake(self.world,(0,64,0));worker=self.water._worker
        self.clock.advance(.01)
        await asyncio.wait_for(worker,1.)
        self.assertFalse(self.water._active);self.assertFalse(self.water._tickets);self.assertIsNone(self.water._worker)
        self.assertIsNone(self.level((1,64,0)))
    async def test_waking_one_world_does_not_simulate_another(self):
        other=self.server.create_instance('other',PlatformGenerator(radius=32))
        source=self.state('water');other.set_block(0,64,0,source,fluid=True)
        self.put((0,64,0));self.water.wake(self.world,(0,64,0));await self.settle()
        self.assertEqual(other.get_block(1,64,0),0);self.assertEqual(other.get_block(0,64,0),source)
    async def test_removal_before_worker_start_releases_handle_and_reservations(self):
        self.water.auto_tick=True;self.put((0,64,0));self.water.wake(self.world,(0,64,0))
        await self.handle.aclose();self.assertIsNone(self.water._worker);self.assertFalse(self.water._tickets)
    async def test_cancelled_flow_callback_retains_the_frontier_for_retry(self):
        self.put((0,64,0));self.water.wake(self.world,(0,64,0))
        async def cancel(event):raise asyncio.CancelledError()
        remove=self.server.events.on(FluidFlowEvent,cancel);self.clock.advance(.3)
        with self.assertRaises(asyncio.CancelledError):await self.water.tick()
        self.assertEqual(self.water.pending_count,1);self.assertEqual(self.water.reserved_count,0)
        remove();await self.settle();self.assertEqual(self.level((1,64,0)),1)


class WaterItemTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32))
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.items=ItemEntitiesModule(self.inventory,physics=False,auto_tick=False);self.item_handle=self.server.install(self.items)
        self.clock=Clock();self.water=WaterFlowModule(self.items,auto_tick=False,clock=self.clock,work_ms=100,rng=random.Random(1))
        self.handle=self.server.install(self.water);self.data=self.water.rules.data
        self.world.set_block(0,64,0,self.data.by_name['water'].default,fluid=True)
        self.flower=self.data.by_name['poppy'].default;self.world.set_block(1,64,0,self.flower)
        self.water.wake(self.world,(0,64,0))
    async def asyncTearDown(self):await self.server.shutdown()
    async def step(self):self.clock.advance(.3);await self.water.tick()
    async def test_washed_flower_drops_once_in_the_same_world_commit(self):
        await self.step();self.assertNotEqual(self.world.get_block(1,64,0),self.flower)
        item_id=self.inventory.data.item_id('poppy');self.assertEqual([e.stack for e in self.items.items],[ItemStack(item_id)])
        for _ in range(10):await self.step()
        self.assertEqual([e.stack for e in self.items.items],[ItemStack(item_id)]);self.assertEqual(self.items.reserved_count,0)
    async def test_full_item_budget_preserves_the_flower_and_water_plan(self):
        self.items.max_items=0;await self.step()
        self.assertEqual(self.world.get_block(1,64,0),self.flower);self.assertFalse(self.items.items)
        self.assertIsNotNone(self.water.paused_reason);self.assertEqual(self.water.pending_count,1)
        self.items.max_items=1024;self.water.resume();await self.step()
        self.assertNotEqual(self.world.get_block(1,64,0),self.flower);self.assertEqual(len(self.items.items),1)
    async def test_item_provider_removal_closes_dependent_water_scheduler(self):
        await self.item_handle.aclose();self.assertFalse(self.water._active)
        self.assertFalse(self.water._heap);self.assertFalse(self.water._tickets)


class WaterNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_bucket_commit_queues_flow_and_tcp_observer_gets_levels(self):
        server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        world=server.create_instance('world',PlatformGenerator(radius=32));server.default_instance=world
        inventory=PlayerInventoryModule();server.install(inventory);creative=CreativeModule(inventory=inventory);server.install(creative)
        clock=Clock();water=WaterFlowModule(auto_tick=False,clock=clock,work_ms=100);server.install(water)
        server.events.on(CommandEvent,lambda e:e.player.send_message('barrier'))
        listener=await server.start();client=None
        try:
            client=await RecordingClient.open(listener.sockets[0].getsockname()[1]);await client.configure('Builder')
            await client.load();await client.barrier();player=next(iter(world.players))
            await inventory.set_item(player,36,inventory.item('water_bucket'))
            # Look down at the floor through the existing bucket ray policy.
            await client.send(UseItem.ID,PacketWriter().write_varint(0).write_varint(1).write_float(0.).write_float(60.).getvalue())
            await client.barrier();self.assertGreater(water.pending_count,0)
            start=len(client.packets)
            for _ in range(20):clock.advance(.3);await water.tick()
            await client.barrier()
            changed=[body for name,body in client.packets[start:] if name=='multi_block_change']
            self.assertTrue(changed);self.assertFalse(water.paused_reason);self.assertIsNone(water.worker_error)
            self.assertTrue(any(water.rules.level(world.get_block(x,64,z))==1 for x in range(-2,3) for z in range(-2,3)))
        finally:
            if client is not None:await client.close()
            await server.shutdown()
