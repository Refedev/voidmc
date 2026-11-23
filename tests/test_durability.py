import asyncio
import unittest
from unittest.mock import patch
from mcserver import PlayerDamageEvent
from mcserver.game_data import game_data
from mcserver.modules.combat import PlayerCombatModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.zombie_loot import ZombieLootModule
from mcserver.world.durability import damage_stack, durability_data
from mcserver.enchantments import canonical_enchantments
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.vitals import Attack
from test_containers import contents
from test_zombie_loot import Rolls
import test_vitals as fixtures
import test_survival as mining_fixtures


class DurabilityTests(unittest.TestCase):
    def test_verified_weapon_costs_and_nonweapons(self):
        data,costs=game_data(),durability_data()
        for name,cost in (('diamond_sword',1),('iron_axe',2),('iron_pickaxe',2),
                          ('iron_shovel',2),('iron_hoe',2),('mace',1),
                          ('trident',1),('bow',0),('shears',0),('diamond_helmet',0)):
            self.assertEqual(costs[data.item_id(name)],cost)

    def test_unbreaking_threshold_and_canonical_components(self):
        from mcserver.protocol.packets.gameplay import ItemStack
        key=canonical_enchantments({'unbreaking':1})[0][0]
        data=game_data()
        original=ItemStack(data.item_id('diamond_sword')).with_damage(5).with_enchantments({'unbreaking':1,'looting':2})
        self.assertIs(damage_stack(original,1,1561,key,Rolls((1<<23)-1)),original)
        worn=damage_stack(original,2,1561,key,Rolls(1<<23,(1<<23)-1))
        self.assertEqual(worn.damage,6)
        self.assertEqual(worn.enchantments,original.enchantments)
        self.assertIsNone(damage_stack(original,2,7,key,Rolls(1<<23,1<<23)))


class WeaponWearTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.VitalNetworkTests.asyncSetUp(self)
        await self.combat_handle.aclose()
        self.inventory=self.creative.inventory_owner
        self.inventory.game_modes=frozenset((0,1,2))
        self.entities=LivingEntitiesModule(clock=self.clock,auto_tick=False)
        self.server.install(self.entities)
        self.combat=PlayerCombatModule(self.vitals,inventory=self.inventory,entities=self.entities,knockback=0.)
        self.combat_handle=self.server.install(self.combat)
    asyncTearDown=fixtures.VitalNetworkTests.asyncTearDown
    client=fixtures.VitalNetworkTests.client
    player=fixtures.VitalNetworkTests.player
    def item(self,name,damage=0,**kwargs):
        return self.inventory.item(name,**kwargs).with_damage(damage)
    async def hit(self,client,entity):
        start=len(client.packets)
        await client.send(Attack.ID,PacketWriter().write_varint(entity.entity_id).getvalue())
        await client.barrier()
        return start

    async def test_last_sword_hit_preserves_looting_then_breaks_for_owner_and_observer(self):
        a=await self.client();b=await self.client('Beta')
        p=self.player(a)
        self.server.install(ZombieLootModule(self.entities,items=self.items,auto_tick=False,rng=Rolls(0,(1<<24)-1,1<<23)))
        sword=self.item('diamond_sword',1560,enchantments={'looting':1})
        await self.inventory.set_item(p,36,sword)
        zombie=await self.entities.spawn(self.world,'zombie',(2.5,64.,1.),max_health=1)
        await a.barrier();await b.barrier()
        bstart=len(b.packets)
        start=await self.hit(a,zombie)
        await b.barrier()
        self.assertTrue(zombie.dead)
        self.assertIsNone(self.inventory.inventories[p].held)
        self.assertEqual(tuple(e.stack for e in self.items.items),(self.inventory.item('rotten_flesh'),))
        for client,index in ((a,start),(b,bstart)):
            breaks=[body for name,body in client.packets[index:] if name=='entity_status' and body[-1]==47]
            self.assertEqual(len(breaks),1)
            r=PacketReader(breaks[0]);self.assertEqual((r.read_int(),r.read_byte()),(p.entity_id,47))
        wire=[body for name,body in a.packets[start:] if name=='window_items']
        self.assertIsNone(contents(wire[-1])[2][36])

    async def test_axe_damage_is_two_and_immune_or_cancelled_hit_does_not_wear(self):
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        axe=self.item('iron_axe',5,enchantments={'sharpness':2})
        await self.inventory.set_item(p,36,axe)
        await self.hit(a,q)
        self.assertEqual(self.inventory.inventories[p].held,axe.with_damage(7))
        await self.hit(a,q)
        self.assertEqual(self.inventory.inventories[p].held.damage,7)
        self.clock.advance(1)
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        try:await self.hit(a,q)
        finally:remove()
        self.assertEqual(self.inventory.inventories[p].held.damage,7)

    async def test_creative_is_exempt_and_stale_inventory_plan_does_not_damage_target(self):
        a=await self.client('CreativeA');b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        await self.inventory.set_item(p,36,self.item('iron_sword',249))
        await self.hit(a,q)
        self.assertEqual(self.inventory.inventories[p].held.damage,249)
        p.game_mode=0
        self.clock.advance(1)
        health=self.vitals.get(q).health
        async def swap(event):
            await self.inventory.set_item(p,36,self.item('iron_axe'))
        remove=self.server.events.on(PlayerDamageEvent,swap)
        try:await self.hit(a,q)
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,health)
        self.assertEqual(self.inventory.inventories[p].held,self.item('iron_axe'))

    async def test_committed_wear_survives_cancelled_target_publish(self):
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        await self.inventory.set_item(p,36,self.item('iron_sword'))
        self.clock.advance(1)
        async def cancelled(*args,**kwargs):raise asyncio.CancelledError()
        start=len(a.packets)
        with patch.object(self.vitals,'_health',cancelled):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(p,q)
        await a.barrier()
        self.assertEqual(self.vitals.get(q).health,14)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
        self.assertFalse(self.combat._fighters[p].busy)
        self.assertTrue(any(n=='window_items' for n,_ in a.packets[start:]))

    async def test_open_menu_uses_native_hotbar_slot_to_clear_broken_weapon(self):
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        # Application-created storage is sufficient to exercise a real menu.
        from mcserver.modules.crafting import CraftingModule
        crafting=CraftingModule(self.inventory);self.server.install(crafting)
        await self.inventory.set_item(p,36,self.item('iron_sword',249))
        self.assertTrue(await crafting.open(p))
        await a.barrier()
        start=await self.hit(a,q)
        slots=[PacketReader(body) for n,body in a.packets[start:] if n=='set_player_inventory']
        self.assertTrue(slots)
        r=slots[-1];self.assertEqual((r.read_varint(),r.read_varint(),r.remaining()),(0,0,0))


class MiningWearTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=mining_fixtures.SurvivalTransactionTests.asyncSetUp
    asyncTearDown=mining_fixtures.SurvivalTransactionTests.asyncTearDown
    add_player=mining_fixtures.SurvivalTransactionTests.add_player
    send=mining_fixtures.SurvivalTransactionTests.send
    dig=mining_fixtures.SurvivalTransactionTests.dig
    finish=mining_fixtures.SurvivalTransactionTests.finish
    equip=mining_fixtures.SurvivalTransactionTests.equip

    async def test_unbreaking_mining_preserves_components_and_break_packet(self):
        item=self.inventory.item('wooden_pickaxe',enchantments={'unbreaking':1}).with_damage(58)
        await self.inventory.set_item(self.player,36,item)
        # Existing stone loot uses no random draws; only durability draws here.
        self.module.rng=Rolls(0)
        await self.finish()
        self.assertEqual(self.inv.held,item)
        self.world.set_block(*self.pos,1)
        self.module.rng=Rolls(1<<23)
        before=len(self.player.connection.writer.data)
        await self.finish()
        self.assertIsNone(self.inv.held)
        from mcserver.protocol.packets.vitals import EntityStatus
        effects=[]
        for frame in self.player.connection.writer.data[before:]:
            r=PacketReader(frame)
            self.assertEqual(r.read_varint(),r.remaining())
            if r.read_varint()==EntityStatus.ID:
                effects.append((r.read_int(),r.read_byte(),r.remaining()))
        self.assertEqual(effects,[(self.player.entity_id,47,0)])
