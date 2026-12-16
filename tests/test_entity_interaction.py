import asyncio
import unittest
from unittest.mock import patch

from mcserver import PlayerEntityInteractEvent,PlayerSpawnEntityEvent
from mcserver.modules.entities import baby_entity_types
from mcserver.modules.entity_age import EntityAgeModule
from mcserver.modules.entity_interaction import EntityInteractionModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import EntityInteract
from mcserver.protocol.vectors import write_lp_vec3
import test_spawn_eggs as fixtures


def baby_flags(client,identity,key=16):
    flags=[]
    for name,body in client.packets:
        if name!='entity_metadata':continue
        reader=PacketReader(body)
        if reader.read_varint()!=identity:continue
        while True:
            index=reader.read_ubyte()
            if index==255:break
            kind=reader.read_varint()
            if kind==0:value=reader.read_byte()
            elif kind==3:value=reader.read_float()
            elif kind==8:value=reader.read_bool()
            elif kind==20:value=reader.read_varint()
            else:raise AssertionError(('unexpected metadata',index,kind))
            if index==key:flags.append(value)
    return flags


class InteractCodecTests(unittest.TestCase):
    def test_fixed_native_26_1_layout_and_id(self):
        packet=EntityInteract.read(PacketReader(bytes.fromhex('ac 02 01 00 01')))
        self.assertEqual(EntityInteract.ID,0x1a)
        self.assertEqual(packet,EntityInteract(300,1,(0.,0.,0.),True))

    def test_native_baby_dimensions_include_non_half_scale_types(self):
        data=baby_entity_types()
        self.assertEqual(len(data),42)
        for name,width,height in [('pig',.45,.45),('zombie',.49,.99),('cow',.45,.7),('horse',.97753906,1.12)]:
            infant,adult=data[name]
            self.assertAlmostEqual(infant.width,width,places=6)
            self.assertAlmostEqual(infant.height,height,places=6)
            self.assertTrue(infant.baby)
            self.assertFalse(adult.baby)
            self.assertEqual(infant.id,adult.id)
        self.assertNotIn('frog',data)
        self.assertNotIn('camel_husk',data)


class InteractTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.SpawnEggTCPTests.asyncSetUp(self)
        self.interactions=EntityInteractionModule(self.inventory,self.entities,vitals=self.vitals)
        self.interact_handle=self.server.install(self.interactions)
        self.age=EntityAgeModule(self.entities,auto_tick=False)
        self.age_handle=self.server.install(self.age)

    asyncTearDown=fixtures.SpawnEggTCPTests.asyncTearDown
    client=fixtures.SpawnEggTCPTests.client
    player=fixtures.SpawnEggTCPTests.player
    equip=fixtures.SpawnEggTCPTests.equip

    async def click(self,c,identity,hand=0,point=(0.,0.,0.),sneaking=False):
        writer=PacketWriter().write_varint(identity).write_varint(hand)
        write_lp_vec3(writer,point)
        writer.write_bool(sneaking)
        await c.send(0x1a,writer.getvalue())
        await c.barrier()

    async def test_right_click_emits_target_hand_and_relative_point(self):
        c=await self.client()
        seen=[]
        self.server.events.on(PlayerEntityInteractEvent,lambda e:seen.append(e))
        mob=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        await self.click(c,mob.entity_id,hand=1,point=(.2,.5,.1),sneaking=True)
        event,=seen
        self.assertIs(event.entity,mob)
        self.assertEqual((event.player,event.hand,event.sneaking,event.item),(self.player(c),1,True,None))
        self.assertAlmostEqual(event.location[1],.5,delta=.0001)
        self.assertEqual(len(self.entities.entities),1)

    async def test_matching_egg_spawns_baby_and_broadcasts_boolean_metadata(self):
        c,p=await self.equip(egg='pig')
        observer=await self.client('Beta')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5),max_health=10.)
        parents=[]
        self.server.events.on(PlayerSpawnEntityEvent,lambda e:parents.append(e.parent))
        await self.click(c,parent.entity_id)
        await observer.barrier()
        child=self.entities.entities[-1]
        self.assertTrue(child.baby)
        self.assertEqual((child.position,child.max_health),(parent.position,10.))
        self.assertEqual(self.inventory.inventories[p].held.count,2)
        self.assertEqual(parents,[parent])
        self.assertEqual(baby_flags(c,child.entity_id),[True])
        self.assertEqual(baby_flags(observer,child.entity_id),[True])

    async def test_creative_offhand_egg_and_baby_parent_allow_child(self):
        c,p=await self.equip('CreativeFamily','cow',1)
        parent=await self.entities.spawn(self.world,'cow',(2.5,64.,.5),baby=True)
        await self.click(c,parent.entity_id,hand=1)
        child=self.entities.entities[-1]
        self.assertIsNot(child,parent)
        self.assertTrue(child.baby)
        self.assertEqual(self.inventory.inventories[p].slots[45].count,3)

    async def test_wrong_egg_and_non_baby_capable_species_preserve_inventory(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'cow',(2.5,64.,.5))
        await self.click(c,parent.entity_id)
        self.assertEqual(len(self.entities.entities),1)
        await self.inventory.set_item(p,36,self.inventory.item('frog_spawn_egg',3))
        frog=await self.entities.spawn(self.world,'frog',(2.5,64.,.5))
        await self.click(c,frog.entity_id)
        self.assertEqual(len(self.entities.entities),2)
        self.assertEqual(self.inventory.inventories[p].held.count,3)
        await self.inventory.set_item(p,36,self.inventory.item('wandering_trader_spawn_egg',3))
        trader=await self.entities.spawn(self.world,'wandering_trader',(2.5,64.,.5))
        await self.click(c,trader.entity_id)
        self.assertEqual(len(self.entities.entities),3)
        self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_growth_uses_20_minute_deadline_metadata_and_resized_physics(self):
        c,p=await self.equip(egg='pig')
        physics=LivingPhysicsModule(self.entities,auto_tick=False)
        self.server.install(physics)
        self.eggs.activate=physics.track
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        await self.click(c,parent.entity_id)
        child=self.entities.entities[-1]
        self.assertAlmostEqual(physics._bodies[child].solver.height,.45,places=6)
        self.clock.advance(1199)
        await self.age.tick()
        self.assertTrue(child.baby)
        self.clock.advance(1)
        await self.age.tick()
        await c.barrier()
        self.assertFalse(child.baby)
        self.assertAlmostEqual(physics._bodies[child].solver.height,.9,places=6)
        self.assertEqual(baby_flags(c,child.entity_id),[True,False])
        self.assertFalse(self.age.queue.pending)

    async def test_baby_zombie_stays_baby_without_age_record(self):
        c,p=await self.equip()
        parent=await self.entities.spawn(self.world,'zombie',(2.5,64.,.5))
        await self.click(c,parent.entity_id)
        child=self.entities.entities[-1]
        self.assertTrue(child.baby)
        self.assertFalse(child.kind.ageable)
        self.assertFalse(self.age.queue.pending)
        self.clock.advance(1200)
        await self.age.tick()
        self.assertTrue(child.baby)

    async def test_far_unknown_unloaded_and_dead_targets_do_not_dispatch(self):
        c,p=await self.equip(egg='pig')
        events=[]
        self.server.events.on(PlayerEntityInteractEvent,lambda e:events.append(e))
        parent=await self.entities.spawn(self.world,'pig',(20.,64.,.5))
        await self.click(c,parent.entity_id)
        await self.click(c,99999)
        await self.entities.move(parent,(2.5,64.,.5))
        with patch.object(type(p),'has_chunk',return_value=False):
            await self.click(c,parent.entity_id)
        await self.entities.damage(parent,1000.)
        await self.click(c,parent.entity_id)
        self.assertFalse(events)
        self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_veto_and_async_parent_move_leave_egg_and_population(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        remove=self.server.events.on(PlayerEntityInteractEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,parent.entity_id)
        remove()
        async def moved(event):await self.entities.move(parent,(3.,64.,.5))
        remove=self.server.events.on(PlayerSpawnEntityEvent,moved)
        await self.click(c,parent.entity_id)
        remove()
        self.assertEqual(len(self.entities.entities),1)
        self.assertEqual(self.inventory.inventories[p].held.count,3)
        self.assertFalse(self.age.queue.slots)
        def hide(event):self.entities._viewers[p].seen.pop(parent.entity_id,None)
        remove=self.server.events.on(PlayerSpawnEntityEvent,hide)
        await self.click(c,parent.entity_id)
        remove()
        self.assertEqual(len(self.entities.entities),1)
        self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_interaction_uninstall_during_callback_invalidates_use(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        async def close(event):await self.interact_handle.aclose()
        self.server.events.on(PlayerEntityInteractEvent,close)
        await self.click(c,parent.entity_id)
        self.assertEqual(len(self.entities.entities),1)
        self.assertEqual(self.inventory.inventories[p].held.count,3)
        self.assertFalse(self.interactions._pending)

    async def test_failure_after_physics_tracking_releases_growth_deadline(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        def fail(child):raise MemoryError('behaviour full')
        self.eggs.activate=fail
        await self.click(c,parent.entity_id)
        self.assertEqual(len(self.entities.entities),1)
        self.assertFalse(self.age.queue.slots)
        self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_late_view_gets_current_baby_then_death_releases_age_record(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        await self.click(c,parent.entity_id)
        child=self.entities.entities[-1]
        observer=await self.client('Beta')
        self.assertEqual(baby_flags(observer,child.entity_id),[True])
        await self.entities.damage(child,1000.)
        self.assertNotIn(child,self.age.queue.slots)

    async def test_growth_pauses_outside_acknowledged_chunks_and_resumes_remaining_time(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        await self.click(c,parent.entity_id)
        child=self.entities.entities[-1]
        self.clock.advance(600)
        await self.entities.move(child,(200.,64.,.5))
        self.assertFalse(self.age.queue.pending)
        self.clock.advance(3600)
        await self.age.tick()
        self.assertTrue(child.baby)
        await self.entities.move(child,parent.position)
        self.clock.advance(599)
        await self.age.tick()
        self.assertTrue(child.baby)
        self.clock.advance(1)
        await self.age.tick()
        self.assertFalse(child.baby)

    async def test_dead_player_invalid_hand_and_open_menu_do_not_dispatch(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        events=[]
        self.server.events.on(PlayerEntityInteractEvent,lambda e:events.append(e))
        await self.click(c,parent.entity_id,hand=2)
        with patch.object(self.inventory,'menu_token',return_value=(self,3)):
            await self.click(c,parent.entity_id)
        await self.vitals.damage(p,1000.,bypass_immunity=True)
        await self.click(c,parent.entity_id)
        self.assertFalse(events)

    async def test_cancelled_interaction_releases_pending_budget(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        entered=asyncio.Event()
        async def blocked(e):
            entered.set()
            await asyncio.Future()
        remove=self.server.events.on(PlayerEntityInteractEvent,blocked)
        from mcserver import InventoryPacketEvent
        event=InventoryPacketEvent(p,self.inventory.inventories[p],EntityInteract(parent.entity_id,0,(0.,0.,0.),False))
        job=asyncio.create_task(self.interactions.on_packet(event))
        await asyncio.wait_for(entered.wait(),1)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):await job
        remove()
        self.assertFalse(self.interactions._pending)
        self.assertEqual(self.inventory.inventories[p].held.count,3)
        await self.click(c,parent.entity_id)
        self.assertEqual(len(self.entities.entities),2)

    async def test_inflight_baby_metadata_is_followed_by_current_adult_flag(self):
        c=await self.client()
        p=self.player(c)
        child=self.entities.create(self.world,'pig',(2.5,64.,.5),baby=True)
        from mcserver.protocol.packets.entities import EntityMetadata
        entered=asyncio.Event();release=asyncio.Event()
        # Initial spawn and metadata now share a single viewer batch.
        original=self.entities._send_batch
        async def blocked(player,packets):
            if player is p and not entered.is_set() and any(
                isinstance(packet,EntityMetadata) and packet.entity_id==child.entity_id
                for packet in packets
            ):
                entered.set()
                await release.wait()
            return await original(player,packets)
        with patch.object(self.entities,'_send_batch',blocked):
            publishing=asyncio.create_task(self.entities.refresh())
            await asyncio.wait_for(entered.wait(),1)
            growing=asyncio.create_task(self.entities.set_baby(child,False))
            await asyncio.sleep(0)
            self.assertFalse(child.baby)
            release.set()
            await asyncio.wait_for(asyncio.gather(publishing,growing),2)
        await c.barrier()
        self.assertEqual(baby_flags(c,child.entity_id),[True,False])

    async def test_growth_retries_cancelled_publication_before_releasing_deadline(self):
        c,p=await self.equip(egg='pig')
        parent=await self.entities.spawn(self.world,'pig',(2.5,64.,.5))
        await self.click(c,parent.entity_id)
        child=self.entities.entities[-1]
        self.clock.advance(1200)
        async def cancelled(**kwargs):raise asyncio.CancelledError()
        with patch.object(self.entities,'refresh',cancelled):
            await self.age.tick()
        self.assertFalse(child.baby)
        self.assertIn(child,self.age._ages)
        self.assertIn(child,self.age.queue.pending)
        self.clock.advance(.1)
        await self.age.tick()
        await c.barrier()
        self.assertEqual(baby_flags(c,child.entity_id)[-1],False)
        self.assertFalse(self.age._ages)
        self.assertFalse(self.age.queue.slots)
