import asyncio
import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import PlayerShootEvent,ItemUseStartEvent
from mcserver.modules.arrows import ArrowsModule
from mcserver.modules.bows import BowModule
from mcserver.modules.food import FoodModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.protocol.buffer import PacketWriter,PacketReader
from mcserver.protocol.packets.gameplay import UseItem,PlayerDigging,SelectHotbar
from mcserver.protocol.packets.play import ClientTickEnd
from mcserver.world.arrow_physics import bow_power,_lookup,arrow_rotation,entry,launch_velocity,arrow_damage,collision_margin
from mcserver.world.experience import f32
import test_durability as fixtures
from test_shields import flags


class Random:
    def random(self):return .5
    def randrange(self,n):return 0


class BowMathTests(unittest.TestCase):
    def test_native_jvm_power_and_trig(self):
        data=json.loads((Path(__file__).parent/'data/bow_native.json').read_text())
        for ticks,expected in data['power']:self.assertEqual(bow_power(ticks),f32(expected),ticks)
        for angle,sine,cosine in data['trig']:
            self.assertEqual(_lookup(angle),f32(sine));self.assertEqual(_lookup(angle,True),f32(cosine))
    def test_native_rotation_with_display_tolerance_and_aabb_entry(self):
        data=json.loads((Path(__file__).parent/'data/bow_native.json').read_text())
        for velocity,yaw,pitch in data['rotation']:
            actual=arrow_rotation(velocity)
            self.assertAlmostEqual(actual[0],yaw,delta=.0001);self.assertAlmostEqual(actual[1],pitch,delta=.0001)
        for start,expected in data['clip']:
            actual=entry((start,.5,.5),(3,.5,.5),(1,0,0,2,1,1))
            self.assertEqual(None if actual is None else actual[0],expected)
    def test_movement_inheritance_grounded_vertical_exclusion(self):
        self.assertEqual(launch_velocity(0,0,1,(.2,.5,.3),True,Random()),(.2,0.,3.3))
        self.assertEqual(launch_velocity(0,0,1,(.2,.5,.3),False,Random()),(.2,.5,3.3))
    def test_damage_power_order_critical_and_collision_age(self):
        self.assertEqual(arrow_damage((0,0,3),5,False,Random()),15)
        class Maximum(Random):
            def randrange(self,n):return n-1
        self.assertEqual(arrow_damage((0,0,3),2,True,Maximum()),10)
        self.assertEqual([collision_margin(t) for t in (0,2,3,8,100)],[0.,0.,f32(.05),f32(.3),f32(.3)])
    def test_empty_tick_codec_reuses_immutable_record(self):
        from dataclasses import FrozenInstanceError
        first=ClientTickEnd.read(PacketReader(b''));second=ClientTickEnd.read(PacketReader(b''))
        self.assertIs(first,second)
        with self.assertRaises((FrozenInstanceError,AttributeError,TypeError)):first.extra=True


class BowTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.WeaponWearTCPTests.asyncSetUp(self)
        self.motion=PlayerMotionModule(self.vitals,equipment=self.inventory.equipment)
        self.server.install(self.motion)
        self.arrows=ArrowsModule(self.inventory,self.vitals,entities=self.entities,auto_tick=False,rng=Random())
        self.arrow_handle=self.server.install(self.arrows)
        self.bow=BowModule(self.inventory,self.vitals,self.arrows,auto_tick=False,rng=Random())
        self.bow_handle=self.server.install(self.bow);self.visibility.extra_packets=self.bow.entity_packets
        self.seq=0
    asyncTearDown=fixtures.WeaponWearTCPTests.asyncTearDown
    client=fixtures.WeaponWearTCPTests.client
    player=fixtures.WeaponWearTCPTests.player
    item=fixtures.WeaponWearTCPTests.item
    async def equipped(self,name='Alpha',hand=0,ammo=8,**enchantments):
        c=await self.client(name);p=self.player(c)
        await self.inventory.set_item(p,45 if hand else 36,self.item('bow',enchantments=enchantments))
        if ammo:await self.inventory.set_item(p,9,self.inventory.item('arrow',ammo))
        return c,p
    async def use(self,c,hand=0):
        self.seq+=1
        await c.send(UseItem.ID,PacketWriter().write_varint(hand).write_varint(self.seq).write_float(0).write_float(0).getvalue())
        await c.barrier()
    async def release(self,c):
        self.seq+=1
        await c.send(PlayerDigging.ID,PacketWriter().write_varint(5).write_ulong(0).write_byte(0).write_varint(self.seq).getvalue())
        await c.barrier()
    async def test_tcp_charge_release_ammo_wear_spawn_owner_and_flags(self):
        c,p=await self.equipped();await self.use(c);self.clock.advance(1);await self.release(c)
        inv=self.inventory.inventories[p];arrow,=self.arrows.arrows
        self.assertEqual(inv.slots[9].count,7);self.assertEqual(inv.held.damage,1)
        self.assertEqual(arrow.velocity,(0.,0.,3.));self.assertTrue(arrow.critical)
        self.assertEqual(self.arrows._spawn_packet(arrow,arrow.position,arrow.velocity).object_data,p.entity_id)
        self.assertEqual(flags(c.packets,p.entity_id)[-2:],[1,0]);self.assertNotIn(p,self.bow._uses)
        self.assertTrue(any(n=='spawn_entity' for n,_ in c.packets))
    async def test_under_three_ticks_does_not_shoot_or_consume(self):
        c,p=await self.equipped();await self.use(c);self.clock.advance(.1);await self.release(c)
        self.assertFalse(self.arrows.arrows);self.assertEqual(self.inventory.inventories[p].slots[9].count,8)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
        await self.use(c);self.clock.advance(.15);await self.release(c)
        self.assertEqual(len(self.arrows.arrows),1);self.assertFalse(self.arrows.arrows[0].critical)
    async def test_ammo_native_priority_excludes_craft_and_cursor(self):
        c,p=await self.equipped(ammo=0);inv=self.inventory.inventories[p]
        inv.slots[1]=self.inventory.item('arrow');inv.cursor=self.inventory.item('arrow')
        self.assertFalse(await self.bow.begin(p,0))
        await self.inventory.set_item(p,9,self.inventory.item('arrow',4))
        await self.inventory.set_item(p,37,self.inventory.item('arrow',3))
        await self.inventory.set_item(p,45,self.inventory.item('arrow',2))
        self.assertTrue(await self.bow.begin(p,0));self.clock.advance(1);self.assertTrue(await self.bow.release(p))
        self.assertEqual((inv.slots[45].count,inv.slots[37].count,inv.slots[9].count),(1,3,4))
        await self.inventory.set_item(p,45,None);self.assertTrue(await self.bow.begin(p,0));self.clock.advance(1);await self.bow.release(p)
        self.assertEqual(inv.slots[37].count,2)
    async def test_infinity_needs_ammo_and_creative_needs_none(self):
        c,p=await self.equipped(ammo=0,infinity=1)
        self.assertFalse(await self.bow.begin(p,0))
        await self.inventory.set_item(p,9,self.inventory.item('arrow'))
        self.assertTrue(await self.bow.begin(p,0));self.clock.advance(1);await self.bow.release(p)
        self.assertEqual(self.inventory.inventories[p].slots[9].count,1)
        self.assertEqual(self.arrows.arrows[-1].pickup,'creative_only')
        d,q=await self.equipped('CreativeA',ammo=0)
        self.assertTrue(await self.bow.begin(q,0));self.clock.advance(1);await self.bow.release(q)
        self.assertEqual(self.inventory.inventories[q].held.damage,0);self.assertEqual(self.arrows.arrows[-1].pickup,'creative_only')
    async def test_special_ammo_priority_consumption_and_infinity(self):
        c,p=await self.equipped(infinity=1)
        inv=self.inventory.inventories[p]
        for item in (self.inventory.item('spectral_arrow'),self.inventory.item('tipped_arrow').with_potion('swiftness')):
            await self.inventory.set_item(p,45,item)
            await self.use(c);self.clock.advance(1);await self.release(c)
            arrow=self.arrows.arrows[-1]
            self.assertEqual((arrow.stack,arrow.pickup),(item,'allowed'))
            self.assertIsNone(inv.slots[45])
            self.assertEqual(inv.slots[9].count,8)
            if item.is_potion('swiftness'):
                self.assertIn((11,1,0xff33ebff-2**32),self.arrows._metadata(arrow,arrow.payload).entries)

    async def test_flame_without_fire_provider_refuses_to_draw(self):
        c,p=await self.equipped()
        await self.inventory.set_item(p,45,None);await self.inventory.set_item(p,36,self.item('bow',enchantments={'flame':1}))
        self.assertFalse(await self.bow.begin(p,0))
    async def test_offhand_break_and_power_punch_snapshot(self):
        c,p=await self.equipped(hand=1,power=5,punch=2)
        await self.inventory.set_item(p,45,self.item('bow',383,enchantments={'power':5,'punch':2}))
        await self.use(c,1);self.clock.advance(1);await self.release(c)
        arrow,=self.arrows.arrows
        self.assertEqual((arrow.base_damage,arrow.punch,arrow.weapon.damage),(5.,2,383))
        self.assertIsNone(self.inventory.inventories[p].slots[45])
        self.assertTrue(any(n=='entity_status' and b[-1]==48 for n,b in c.packets))
    async def test_shoot_veto_and_stale_inventory_do_not_spend_resources(self):
        c,p=await self.equipped()
        remove=self.server.events.on(PlayerShootEvent,lambda e:setattr(e,'cancelled',True))
        await self.bow.begin(p,0);self.clock.advance(1)
        try:self.assertFalse(await self.bow.release(p))
        finally:remove()
        async def change(e):await self.inventory.set_item(p,9,self.inventory.item('arrow',7))
        remove=self.server.events.on(PlayerShootEvent,change)
        await self.bow.begin(p,0);self.clock.advance(1)
        try:self.assertFalse(await self.bow.release(p))
        finally:remove()
        self.assertFalse(self.arrows.arrows);self.assertEqual(self.arrows._reserved,0)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
    async def test_capacity_reservation_and_hook_velocity(self):
        c,p=await self.equipped();self.arrows.max_items=1
        async def capacity(e):
            with self.assertRaises(MemoryError):self.arrows.reserve(self.world,(5.,65.,5.),(0.,0.,0.))
            e.velocity=(1.,.2,0.)
        remove=self.server.events.on(PlayerShootEvent,capacity)
        await self.bow.begin(p,0);self.clock.advance(1)
        try:self.assertTrue(await self.bow.release(p))
        finally:remove()
        self.assertEqual(self.arrows.arrows[0].velocity,(1.,.2,0.))
        await self.bow.begin(p,0);self.clock.advance(1);self.assertFalse(await self.bow.release(p))
        self.assertEqual(self.inventory.inventories[p].slots[9].count,7)
    async def test_late_spawn_cancel_keeps_commit_and_repairs_inventory(self):
        c,p=await self.equipped();await self.bow.begin(p,0);self.clock.advance(1);start=len(c.packets)
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.arrows,'refresh',fail):
            with self.assertRaises(asyncio.CancelledError):await self.bow.release(p)
        await c.barrier()
        self.assertEqual(len(self.arrows.arrows),1);self.assertEqual(self.inventory.inventories[p].held.damage,1)
        self.assertEqual(self.inventory.inventories[p].slots[9].count,7)
        self.assertTrue(any(n=='window_items' for n,_ in c.packets[start:]))
        await self.arrows.refresh()
    async def test_switch_and_duration_cancel_without_auto_fire(self):
        c,p=await self.equipped();await self.use(c)
        await c.send(SelectHotbar.ID,PacketWriter().write_short(1).getvalue());await c.barrier()
        self.assertNotIn(p,self.bow._uses);self.assertFalse(self.arrows.arrows)
        await c.send(SelectHotbar.ID,PacketWriter().write_short(0).getvalue());await c.barrier();await self.use(c)
        self.clock.advance(3600);await self.bow.tick()
        self.assertNotIn(p,self.bow._uses);self.assertFalse(self.arrows.arrows)
    async def test_food_takes_use_and_stale_bow_does_not_clear_flags(self):
        c,p=await self.equipped();food=FoodModule(self.inventory,self.vitals,auto_tick=False);self.server.install(food)
        self.vitals.get(p).food=10
        await self.inventory.set_item(p,45,self.inventory.item('bread'))
        await self.bow.begin(p,0);self.assertTrue(await food.begin(p,1))
        self.assertNotIn(p,self.bow._uses);self.assertEqual(self.inventory.item_use_hand(p),1)
        await self.bow.stop(p);self.assertEqual(self.inventory.item_use_hand(p),1)
    async def test_tick_end_keeps_last_movement_then_zeros_without_changing_impulse(self):
        c,p=await self.equipped();state=self.motion._ensure(p)
        state.known=(.2,.3,.4);state.received_movement=True;state.velocity=(1.,2.,3.)
        await c.send(ClientTickEnd.ID,b'');await c.barrier()
        self.assertEqual(self.motion.known_movement(p),(.2,.3,.4))
        await c.send(ClientTickEnd.ID,b'');await c.barrier()
        self.assertEqual(self.motion.known_movement(p),(0.,0.,0.));self.assertEqual(self.motion.velocity(p),(1.,2.,3.))
    async def test_no_idle_worker_and_parent_close_releases_all_state(self):
        c,p=await self.equipped();self.assertIsNone(self.arrows._worker);self.assertIsNone(self.bow.queue.worker)
        await self.bow.begin(p,0);await self.arrow_handle.aclose()
        self.assertFalse(self.bow._active);self.assertFalse(self.bow._uses);self.assertFalse(self.bow._pending)
        self.assertFalse(self.bow.queue.slots);self.assertFalse(self.inventory._use_owners)
    async def test_invalid_shot_velocity_and_stale_pose_leave_inventory_intact(self):
        c,p=await self.equipped()
        remove=self.server.events.on(PlayerShootEvent,lambda e:setattr(e,'velocity',(math.nan,0.,0.)))
        await self.bow.begin(p,0);self.clock.advance(1)
        try:
            with self.assertRaises(ValueError):await self.bow.release(p)
        finally:remove()
        def moved(e):p._handler.x+=1
        remove=self.server.events.on(PlayerShootEvent,moved)
        await self.bow.begin(p,0);self.clock.advance(1)
        try:self.assertFalse(await self.bow.release(p))
        finally:remove()
        self.assertFalse(self.arrows.arrows);self.assertEqual(self.inventory.inventories[p].held.damage,0)
        self.assertEqual(self.inventory.inventories[p].slots[9].count,8)
    async def test_use_packet_snaps_rotation_without_replacing_known_movement(self):
        c,p=await self.equipped();state=self.motion._ensure(p);state.known=(.2,0.,0.)
        self.seq+=1
        await c.send(UseItem.ID,PacketWriter().write_varint(0).write_varint(self.seq).write_float(450).write_float(0).getvalue())
        await c.barrier();self.assertEqual(p.rotation,(90.,0.));self.assertEqual(state.known,(.2,0.,0.))
        self.clock.advance(1);await self.release(c)
        self.assertAlmostEqual(self.arrows.arrows[0].vx,-2.8)
