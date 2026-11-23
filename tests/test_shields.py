import asyncio
import math
import unittest
from unittest.mock import patch
from mcserver import PlayerDamageEvent,ItemUseStartEvent
from mcserver.modules.shields import ShieldModule
from mcserver.modules.food import FoodModule
from mcserver.protocol.buffer import PacketWriter,PacketReader
from mcserver.protocol.packets.gameplay import UseItem,PlayerDigging,SelectHotbar
from mcserver.protocol.packets.play import SetPlayerRotation
from mcserver.world.durability import damage_stack
from test_zombie_loot import Rolls
import test_durability as wear_fixtures


def flags(packets,entity_id):
    result=[]
    for name,body in packets:
        if name!='entity_metadata':continue
        r=PacketReader(body)
        if r.read_varint()==entity_id and r.read_ubyte()==8 and r.read_varint()==0:
            result.append(r.read_byte())
    return result


class ShieldTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await wear_fixtures.WeaponWearTCPTests.asyncSetUp(self)
        self.shield=ShieldModule(self.inventory,self.vitals,auto_tick=False)
        self.shield_handle=self.server.install(self.shield)
        self.visibility.extra_packets=self.shield.entity_packets
        self.seq=0
    asyncTearDown=wear_fixtures.WeaponWearTCPTests.asyncTearDown
    client=wear_fixtures.WeaponWearTCPTests.client
    player=wear_fixtures.WeaponWearTCPTests.player
    item=wear_fixtures.WeaponWearTCPTests.item
    hit=wear_fixtures.WeaponWearTCPTests.hit

    async def pair(self):
        a,b=await self.client(),await self.client('Beta')
        p,q=self.player(a),self.player(b)
        await self.inventory.set_item(p,36,self.item('iron_sword'))
        await self.inventory.set_item(q,45,self.item('shield'))
        # Beta is east of Alpha. Native yaw 90 faces west toward the attacker.
        await b.send(SetPlayerRotation.ID,PacketWriter().write_float(90).write_float(0).write_ubyte(1).getvalue())
        await b.barrier()
        self.clock.advance(1)  # Equip changed the weapon type; prepare a charged hit.
        return a,b,p,q

    async def use(self,client,hand=1):
        self.seq+=1
        w=PacketWriter().write_varint(hand).write_varint(self.seq).write_float(0).write_float(0)
        await client.send(UseItem.ID,w.getvalue())
        await client.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==self.seq)
        await client.barrier()
    async def release(self,c):
        self.seq+=1
        w=PacketWriter().write_varint(5).write_ulong(0).write_byte(0).write_varint(self.seq)
        await c.send(PlayerDigging.ID,w.getvalue())
        await c.barrier()

    async def test_native_delay_front_block_rear_damage_and_release(self):
        a,b,p,q=await self.pair()
        await self.use(b)
        await self.hit(a,q)
        self.assertEqual(self.vitals.get(q).health,14)
        self.clock.advance(.5)
        start=len(b.packets)
        self.assertFalse(await self.combat.attack(p,q))
        await b.barrier()
        self.assertEqual(self.vitals.get(q).health,14)
        # Second strike is partially charged; check the shield's real cost.
        self.assertGreater(self.inventory.inventories[q].slots[45].damage,0)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
        self.assertTrue(any(n=='sound_effect' for n,_ in b.packets[start:]))
        await b.send(SetPlayerRotation.ID,PacketWriter().write_float(270).write_float(0).write_ubyte(1).getvalue())
        await b.barrier();self.clock.advance(1)
        self.assertTrue(await self.combat.attack(p,q))
        await self.release(b)
        self.assertNotIn(q,self.shield._uses)
        self.assertEqual(flags(b.packets,q.entity_id)[-1],0)

    async def test_raw_damage_is_blocked_before_armor_and_axe_disables_both_hands(self):
        a,b,p,q=await self.pair()
        for slot,name in ((5,'diamond_helmet'),(6,'diamond_chestplate'),(7,'diamond_leggings'),(8,'diamond_boots')):
            await self.inventory.set_item(q,slot,self.item(name))
        await self.inventory.set_item(p,36,self.item('iron_axe'))
        self.clock.advance(1)
        await self.use(b);self.clock.advance(.25)
        self.assertFalse(await self.combat.attack(p,q));await b.barrier()
        self.assertEqual(self.vitals.get(q).health,20)
        # Default iron axe deals 9 raw points, independently of the armor.
        self.assertEqual(self.inventory.inventories[q].slots[45].damage,10)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
        self.assertNotIn(q,self.shield._uses)
        cooldown=[PacketReader(x) for n,x in b.packets if n=='set_cooldown'][-1]
        self.assertEqual((cooldown.read_string(),cooldown.read_varint()),('minecraft:shield',100))
        await self.use(b)
        self.assertNotIn(q,self.shield._uses)
        self.clock.advance(5)
        await self.shield.tick();await b.barrier()
        await self.use(b)
        self.assertIn(q,self.shield._uses)

    async def test_cancellation_bypass_and_deadline_do_not_consume_shield(self):
        a,b,p,q=await self.pair();await self.use(b);self.clock.advance(.25)
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        try:self.assertFalse(await self.vitals.damage(q,10,attacker=p))
        finally:remove()
        self.assertEqual(self.inventory.inventories[q].slots[45].damage,0)
        self.assertTrue(await self.vitals.damage(q,4,damage_type='minecraft:magic',attacker=p))
        self.assertEqual(self.vitals.get(q).health,16)
        self.assertEqual(self.inventory.inventories[q].slots[45].damage,0)
        self.clock.advance(3600);await self.shield.tick()
        self.assertNotIn(q,self.shield._uses)

    async def test_last_offhand_block_breaks_and_late_network_cancel_keeps_state(self):
        a,b,p,q=await self.pair()
        await self.inventory.set_item(q,45,self.item('shield',335))
        await self.use(b);self.clock.advance(.25)
        start=len(b.packets)
        async def cancelled(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_entity',cancelled):
            with self.assertRaises(asyncio.CancelledError):await self.vitals.damage(q,5,attacker=p,damage_type='minecraft:player_attack')
        self.assertIsNone(self.inventory.inventories[q].slots[45])
        self.assertNotIn(q,self.shield._uses)
        self.assertEqual(self.vitals.get(q).health,20)
        self.assertFalse(self.vitals.get(q).busy)
        await b.barrier()
        self.assertTrue(any(n=='window_items' for n,_ in b.packets[start:]))

    async def test_mainhand_flags_late_viewer_and_other_use_ownership(self):
        a,b,p,q=await self.pair()
        await self.inventory.set_item(q,36,self.item('shield'))
        await self.use(b,0)
        c=await self.client('Later');await c.barrier()
        self.assertIn(1,flags(c.packets,q.entity_id))
        food=FoodModule(self.inventory,self.vitals,auto_tick=False)
        self.server.install(food)
        self.visibility.extra_packets=lambda p:self.shield.entity_packets(p)+food.entity_packets(p)
        await self.inventory.set_item(q,45,self.inventory.item('apple'))
        await self.vitals.set_food(q,10)
        await self.use(b,1)
        self.assertNotIn(q,self.shield._uses)
        self.assertIn(q,food._uses)
        await self.use(b,0)
        self.assertIn(q,self.shield._uses)
        self.assertNotIn(q,food._uses)
        await b.send(SelectHotbar.ID,PacketWriter().write_short(1).getvalue())
        await b.barrier()
        self.assertNotIn(q,self.shield._uses)
        self.assertNotIn(q,self.inventory._use_owners)

    async def test_pending_begin_hook_cannot_activate_after_module_removal(self):
        a,b,p,q=await self.pair()
        async def remove(event):
            await self.shield_handle.aclose()
        self.server.events.on(ItemUseStartEvent,remove)
        await self.use(b)
        self.assertFalse(self.shield._uses or self.shield._pending or self.shield.queue.slots)
        self.assertNotIn(q,self.inventory._use_owners)

    async def test_delay_boundary_damage_threshold_and_use_limit(self):
        a,b,p,q=await self.pair()
        self.assertIsNone(self.shield.queue.worker)
        await self.use(b);self.clock.advance(.249)
        self.assertTrue(await self.vitals.damage(q,4,attacker=p,damage_type='minecraft:player_attack'))
        self.assertEqual(self.inventory.inventories[q].slots[45].damage,0)
        self.clock.advance(.001)
        self.assertFalse(await self.vitals.damage(q,4,attacker=p,damage_type='minecraft:player_attack'))
        self.assertEqual(self.vitals.get(q).health,16)
        self.assertEqual(self.inventory.inventories[q].slots[45].damage,5)
        await b.barrier()
        start=len(b.packets)
        self.assertFalse(await self.vitals.damage(q,2.99,attacker=p,damage_type='minecraft:player_attack'))
        await b.barrier()
        self.assertFalse(any(n=='window_items' for n,_ in b.packets[start:]))
        self.shield.queue.capacity=1
        await self.inventory.set_item(p,45,self.item('shield'))
        await self.use(a)
        self.assertNotIn(p,self.shield._uses)
        await self.release(b)
        await self.use(a)
        self.assertIn(p,self.shield._uses)

    async def test_release_during_async_begin_does_not_leave_claim_or_metadata(self):
        a,b,p,q=await self.pair()
        entered,done=asyncio.Event(),asyncio.Event()
        async def wait(event):
            entered.set()
            await done.wait()
        remove=self.server.events.on(ItemUseStartEvent,wait)
        task=asyncio.create_task(self.shield.begin(q,1))
        try:
            await asyncio.wait_for(entered.wait(),2)
            await self.release(b)
        finally:
            done.set();remove()
        self.assertFalse(await task)
        self.assertFalse(self.shield._pending or self.shield._uses or self.shield.queue.slots)
        self.assertNotIn(q,self.inventory._use_owners)

    async def test_new_shield_use_after_food_commit_survives_old_publication(self):
        from mcserver import PlayerConsumedEvent
        a,b,p,q=await self.pair()
        food=FoodModule(self.inventory,self.vitals,auto_tick=False)
        self.server.install(food)
        await self.inventory.set_item(q,36,self.item('shield'))
        await self.inventory.set_item(q,45,self.inventory.item('apple'))
        await self.vitals.set_food(q,10)
        await self.use(b,1)
        self.assertIn(q,food._uses)
        async def lift(event):
            self.assertTrue(await self.shield.begin(q,0))
        self.server.events.on(PlayerConsumedEvent,lift)
        self.clock.advance(2)
        start=len(b.packets)
        await food.queue.step();await b.barrier()
        self.assertIn(q,self.shield._uses)
        self.assertEqual(flags(b.packets[start:],q.entity_id)[-1],1)
        self.assertEqual(self.inventory.item_use_hand(q),0)


class LargeDurabilityTests(unittest.TestCase):
    def test_large_unbreaking_uses_native_bounded_normal_branch(self):
        from mcserver.game_data import game_data
        from mcserver.enchantments import canonical_enchantments
        from mcserver.protocol.packets.gameplay import ItemStack
        class Normal:
            def gauss(self,mu,sigma):return 0.
            def randrange(self,*args):raise AssertionError('large hit must avoid per-point loop')
        key=canonical_enchantments({'unbreaking':1})[0][0]
        item=ItemStack(game_data().item_id('shield')).with_enchantments({'unbreaking':1})
        self.assertIsNone(damage_stack(item,1000000,336,key,Normal()))
