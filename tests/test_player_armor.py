import asyncio
import unittest
from unittest.mock import patch

from mcserver import PlayerDamageEvent
from mcserver.enchantments import canonical_enchantments
from mcserver.game_data import game_data
from mcserver.modules.player_armor import PlayerArmorModule, armor_data
from mcserver.modules.armor_enchantments import ArmorEnchantmentsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ItemStack
from mcserver.protocol.packets.play import SetPlayerRotation
from mcserver.world.durability import damage_stack
from test_containers import contents
from test_zombie_loot import Rolls
from test_visibility import parse_equipment
import test_durability as fixtures

ARMOR=((5,'diamond_helmet'),(6,'diamond_chestplate'),(7,'diamond_leggings'),(8,'diamond_boots'))


class ArmorDataTests(unittest.TestCase):
    def test_pinned_default_components_and_native_damage_tags(self):
        data,flags=armor_data();items=game_data()
        self.assertEqual((data['version'],data['protocol']),('26.1',775))
        self.assertEqual(len(flags),len(items.item_stacks))
        for name in ('diamond_helmet','turtle_helmet','leather_boots','netherite_leggings'):
            self.assertEqual(flags[items.item_id(name)]&3,3)
        self.assertFalse(flags[items.item_id('elytra')]&1)
        self.assertFalse(flags[items.item_id('carved_pumpkin')]&1)
        self.assertIn('minecraft:fall',data['bypasses_armor'])
        self.assertNotIn('minecraft:in_fire',data['bypasses_armor'])
        self.assertIn('minecraft:lava',data['damage_resistant'][items.item_id('netherite_chestplate')])
        self.assertEqual(data['break_status'],{5:49,6:50,7:51,8:52})

    def test_armor_unbreaking_uses_native_fraction_and_preserves_components(self):
        key=canonical_enchantments({'unbreaking':3})[0][0]
        item=ItemStack(game_data().item_id('diamond_helmet')).with_damage(7).with_enchantments({'unbreaking':3,'protection':2})
        # Armor level III prevents 6/20 = .3, tools prevent 3/4 = .75.
        at_half=Rolls(1<<23)
        self.assertEqual(damage_stack(item,1,363,key,at_half,armor=True),item.with_damage(8))
        self.assertIs(damage_stack(item,1,363,key,Rolls(1<<23)),item)
        self.assertIs(damage_stack(item,1,363,key,Rolls(0),armor=True),item)
        self.assertIsNone(damage_stack(item.with_damage(362),1,363,key,Rolls(1<<23),armor=True))


class PlayerArmorTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.WeaponWearTCPTests.asyncSetUp(self)
        self.armor=PlayerArmorModule(self.vitals,self.inventory,rng=Rolls(1<<23))
        self.armor_handle=self.server.install(self.armor)
    asyncTearDown=fixtures.WeaponWearTCPTests.asyncTearDown
    client=fixtures.WeaponWearTCPTests.client
    player=fixtures.WeaponWearTCPTests.player
    item=fixtures.WeaponWearTCPTests.item
    hit=fixtures.WeaponWearTCPTests.hit

    async def equip(self,player,*,last=False,enchantments=None):
        for slot,name in ARMOR:
            maximum=self.inventory.data.item_info(self.inventory.data.item_id(name))[0]
            await self.inventory.set_item(player,slot,self.item(name,maximum-1 if last else 0,
                                                               enchantments=enchantments))

    def damages(self,p):return tuple(self.inventory.inventories[p].slots[s].damage for s,_ in ARMOR)

    async def damage(self,p,amount,**kwargs):
        return await self.vitals.damage(p,amount,damage_type=kwargs.pop('damage_type','minecraft:mob_attack'),**kwargs)

    async def test_raw_immunity_difference_precedes_armor_and_wears_once_per_accepted_hit(self):
        a=await self.client();p=self.player(a);await self.equip(p)
        self.assertTrue(await self.damage(p,8));self.assertEqual(self.damages(p),(2,2,2,2))
        self.assertFalse(await self.damage(p,8));self.assertEqual(self.damages(p),(2,2,2,2))
        self.assertTrue(await self.damage(p,12));self.assertEqual(self.damages(p),(3,3,3,3))
        # Native armor sees raw 8 then raw (12-8)=4, not two reduced amounts.
        self.assertAlmostEqual(self.vitals.get(p).health,16.8,places=5)
        self.assertEqual(self.vitals.get(p).last_damage,12)
        self.clock.advance(.5)
        self.assertTrue(await self.damage(p,1));self.assertEqual(self.damages(p),(4,4,4,4))

    async def test_break_four_slots_reaches_owner_observer_and_hidden_open_menu(self):
        a,b=await self.client(),await self.client('Beta');p=self.player(a)
        await self.equip(p,last=True)
        from mcserver.modules.crafting import CraftingModule
        crafting=CraftingModule(self.inventory);self.server.install(crafting)
        self.assertTrue(await crafting.open(p));await a.barrier();await b.barrier()
        start,other=len(a.packets),len(b.packets)
        self.assertTrue(await self.damage(p,4));await a.barrier();await b.barrier()
        self.assertEqual(tuple(self.inventory.inventories[p].slots[5:9]),(None,)*4)
        for client,index in ((a,start),(b,other)):
            breaks=[body[-1] for name,body in client.packets[index:] if name=='entity_status']
            self.assertEqual(breaks,[49,50,51,52])
        current=contents([body for name,body in a.packets[start:] if name=='window_items'][-1])[2]
        self.assertEqual(tuple(current[5:9]),(None,)*4)
        slots=[]
        for name,body in a.packets[start:]:
            if name=='set_player_inventory':
                r=PacketReader(body);slot=r.read_varint();empty=r.read_varint()
                if slot in (36,37,38,39):slots.append((slot,empty,r.remaining()))
        self.assertEqual(slots,[(39,0,0),(38,0,0),(37,0,0),(36,0,0)])
        equipment={}
        for name,body in b.packets[other:]:
            if name=='entity_equipment':
                identity,values=parse_equipment(body)
                if identity==p.entity_id:equipment.update(values)
        self.assertEqual({s:equipment[s] for s in (2,3,4,5)},{2:None,3:None,4:None,5:None})

    async def test_protection_resistance_and_absorption_do_not_reduce_wear(self):
        a=await self.client();p=self.player(a)
        await self.equip(p,enchantments={'protection':4})
        self.server.install(ArmorEnchantmentsModule(self.vitals,self.inventory))
        effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(effects)
        await effects.apply(p,'resistance',amplifier=4,duration=200)
        self.assertTrue(await self.damage(p,8))
        self.assertEqual(self.vitals.get(p).health,20);self.assertEqual(self.damages(p),(2,2,2,2))
        await effects.remove(p)
        self.clock.advance(.5);await self.vitals.set_absorption(p,10)
        self.assertTrue(await self.damage(p,8))
        self.assertEqual(self.vitals.get(p).health,20);self.assertEqual(self.damages(p),(4,4,4,4))
        self.assertLess(self.vitals.get(p).absorption,10)

    async def test_broken_armor_loses_enchantments_before_magic_reduction(self):
        a=await self.client();p=self.player(a)
        await self.equip(p,last=True,enchantments={'protection':4})
        magic=ArmorEnchantmentsModule(self.vitals,self.inventory);self.server.install(magic)
        self.assertTrue(await self.damage(p,4))
        # Last-tick armor attributes protect this hit; the now-broken stacks
        # contribute no enchantment points to the subsequent magic stage.
        self.assertAlmostEqual(self.vitals.get(p).health,19.04,places=5)
        self.assertEqual(tuple(self.inventory.inventories[p].slots[5:9]),(None,)*4)
        self.assertEqual(magic.modify_damage(p,4,'minecraft:mob_attack'),4)

    async def test_fire_resistance_and_native_netherite_immunity_elytra_and_bypass(self):
        a=await self.client();p=self.player(a)
        await self.inventory.set_item(p,5,self.item('diamond_helmet'))
        await self.inventory.set_item(p,6,self.item('netherite_chestplate'))
        await self.inventory.set_item(p,7,self.item('diamond_leggings'))
        await self.inventory.set_item(p,8,self.item('diamond_boots'))
        effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(effects)
        await effects.apply(p,'fire_resistance',duration=200)
        self.assertFalse(await self.damage(p,4,damage_type='minecraft:in_fire'))
        self.assertEqual(self.damages(p),(0,0,0,0));self.assertEqual(self.vitals.get(p).health,20)
        await effects.remove(p)
        self.assertTrue(await self.damage(p,4,damage_type='minecraft:in_fire'))
        self.assertEqual(self.damages(p),(1,0,1,1))
        self.clock.advance(.5)
        self.assertTrue(await self.damage(p,1,damage_type='minecraft:fall'))
        self.assertEqual(self.damages(p),(1,0,1,1))
        await self.inventory.set_item(p,6,self.item('elytra'))
        self.clock.advance(.5);self.assertTrue(await self.damage(p,4))
        self.assertEqual(self.inventory.inventories[p].slots[6].damage,0)

    async def test_shield_blocks_before_armor_and_weapon_wear(self):
        a,b=await self.client(),await self.client('Beta');p,q=self.player(a),self.player(b)
        await self.equip(q)
        await self.inventory.set_item(p,36,self.item('iron_sword'))
        self.clock.advance(1)
        await self.inventory.set_item(q,45,self.item('shield'))
        from mcserver.modules.shields import ShieldModule
        shield=ShieldModule(self.inventory,self.vitals,auto_tick=False);self.server.install(shield)
        await b.send(SetPlayerRotation.ID,PacketWriter().write_float(90).write_float(0).write_ubyte(1).getvalue())
        await b.barrier()
        self.assertTrue(await shield.begin(q,1));self.clock.advance(.25)
        self.assertFalse(await self.combat.attack(p,q))
        self.assertEqual(self.damages(q),(0,0,0,0));self.assertEqual(self.vitals.get(q).health,20)
        self.assertEqual(self.inventory.inventories[q].slots[45].damage,7)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)

    async def test_melee_owner_applies_armor_once_and_attack_events_receive_raw_damage(self):
        a,b=await self.client(),await self.client('Beta');p,q=self.player(a),self.player(b)
        await self.equip(q);await self.inventory.set_item(p,36,self.item('iron_sword'))
        self.clock.advance(1)
        amounts=[];self.server.events.on(PlayerDamageEvent,lambda e:amounts.append(e.amount))
        await self.hit(a,q)
        self.assertEqual(amounts,[6.]);self.assertEqual(self.damages(q),(1,1,1,1))
        self.assertAlmostEqual(self.vitals.get(q).health,18.44,places=5)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)

    async def test_zombie_attack_uses_raw_damage_once_and_wears_canonical_armor(self):
        a=await self.client();p=self.player(a);await self.equip(p)
        from mcserver.modules.living_physics import LivingPhysicsModule
        from mcserver.modules.zombies import ZombieModule
        motion=LivingPhysicsModule(self.entities,auto_tick=False);self.server.install(motion)
        zombies=ZombieModule(motion,self.vitals,equipment=self.inventory.equipment,auto_tick=False)
        self.server.install(zombies)
        entity=await self.entities.spawn(self.world,'zombie',(1.5,64.,.5));zombies.track(entity)
        await a.barrier()
        amounts=[];self.server.events.on(PlayerDamageEvent,lambda e:amounts.append(e.amount))
        self.assertTrue(await zombies.attack(entity,p))
        self.assertEqual(amounts,[3.]);self.assertEqual(self.damages(p),(1,1,1,1))
        self.assertAlmostEqual(self.vitals.get(p).health,19.31,places=5)
        self.assertFalse(await zombies.attack(entity,p));self.assertEqual(self.damages(p),(1,1,1,1))

    async def test_canonical_armor_uses_armor_unbreaking_probability(self):
        a=await self.client();p=self.player(a)
        helmet=self.item('diamond_helmet',7,enchantments={'unbreaking':3})
        await self.inventory.set_item(p,5,helmet)
        self.armor.rng=Rolls(1<<23,0)
        self.assertTrue(await self.damage(p,4))
        self.assertEqual(self.inventory.inventories[p].slots[5],helmet.with_damage(8))
        self.clock.advance(.5);self.assertTrue(await self.damage(p,4))
        self.assertEqual(self.inventory.inventories[p].slots[5],helmet.with_damage(8))

    async def test_lethal_damage_drops_the_committed_worn_armor_once(self):
        a=await self.client();p=self.player(a)
        self.assertTrue(await self.damage(p,19,damage_type='minecraft:generic'))
        await self.equip(p);self.clock.advance(.5)
        from mcserver.modules.death import PlayerDeathModule
        self.server.install(PlayerDeathModule(self.vitals,self.items))
        self.assertTrue(await self.damage(p,16))
        self.assertTrue(self.vitals.get(p).dead)
        self.assertEqual(tuple(self.inventory.inventories[p].slots[5:9]),(None,)*4)
        self.assertCountEqual(tuple(e.stack for e in self.items.items),tuple(self.item(name,4) for _,name in ARMOR))
        self.assertFalse(await self.damage(p,16));self.assertEqual(len(self.items.items),4)

    async def test_removing_armor_owner_during_damage_hook_rejects_the_old_pipeline(self):
        a,b=await self.client(),await self.client('Beta');p,q=self.player(a),self.player(b)
        await self.equip(q);await self.inventory.set_item(p,36,self.item('iron_sword'))
        remove=self.server.events.on(PlayerDamageEvent,lambda e:self.armor_handle.aclose())
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,20);self.assertEqual(self.damages(q),(0,0,0,0))
        self.assertEqual(self.inventory.inventories[p].held.damage,0)

    async def test_falling_helmet_wear_precedes_immunity_and_helmet_reduction(self):
        a=await self.client();p=self.player(a);await self.equip(p)
        self.assertTrue(await self.damage(p,8,damage_type='minecraft:falling_anvil'))
        # Helmet costs 2, then all four cost 1 from the post-helmet raw six.
        self.assertEqual(self.damages(p),(3,1,1,1));self.assertEqual(self.vitals.get(p).last_damage,6)
        before=self.vitals.get(p).health
        self.assertFalse(await self.damage(p,8,damage_type='minecraft:falling_anvil'))
        self.assertEqual(self.damages(p),(5,1,1,1));self.assertEqual(self.vitals.get(p).health,before)
        # Removing the helmet removes its 25% falling-object reduction.
        await self.inventory.set_item(p,5,None);self.clock.advance(.5)
        self.assertTrue(await self.damage(p,8,damage_type='minecraft:falling_anvil'))
        self.assertEqual(self.vitals.get(p).last_damage,8)

    async def test_creative_veto_and_stale_modifier_never_wear_old_or_replacement_armor(self):
        a=await self.client('CreativeA');p=self.player(a);await self.equip(p)
        self.assertFalse(await self.damage(p,8));self.assertEqual(self.damages(p),(0,0,0,0))
        p.game_mode=0
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        try:self.assertFalse(await self.damage(p,8))
        finally:remove()
        self.assertEqual(self.damages(p),(0,0,0,0))
        replacement=self.item('iron_helmet',4)
        def swap(player,amount,kind):
            inv=self.inventory.inventories[player];inv.slots[5]=replacement;inv.bump();return amount
        remove=self.vitals.add_damage_modifier(swap)
        try:self.assertFalse(await self.damage(p,8))
        finally:remove()
        self.assertEqual(self.inventory.inventories[p].slots[5],replacement)
        self.assertEqual(self.vitals.get(p).health,20);self.assertEqual(self.damages(p),(4,0,0,0))

    async def test_committed_break_survives_cancelled_health_publish_and_repairs_latest_inventory(self):
        a=await self.client();p=self.player(a)
        await self.inventory.set_item(p,5,self.item('diamond_helmet',362));start=len(a.packets)
        replacement=self.item('iron_helmet',3)
        async def cancelled(*args):
            await self.inventory.set_item(p,5,replacement)
            raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',cancelled):
            with self.assertRaises(asyncio.CancelledError):await self.damage(p,4)
        await a.barrier()
        self.assertEqual(self.inventory.inventories[p].slots[5],replacement)
        self.assertFalse(self.vitals.get(p).busy)
        self.assertEqual([b[-1] for n,b in a.packets[start:] if n=='entity_status'],[49])
        r=PacketReader([b for n,b in a.packets[start:] if n=='window_items'][-1])
        self.assertEqual(r.read_varint(),0);r.read_varint();self.assertEqual(r.read_varint(),46)
        for _ in range(5):self.assertEqual(r.read_varint(),0)
        self.assertEqual((r.read_varint(),r.read_varint()),(1,replacement.item_id))
        self.assertEqual((r.read_varint(),r.read_varint(),r.read_varint(),r.read_varint()),(1,0,3,3))
        for _ in range(41):self.assertEqual(r.read_varint(),0)
        self.assertEqual(r.remaining(),0)

    async def test_install_remove_dependency_and_idle_without_per_player_tasks(self):
        a=await self.client();p=self.player(a);await self.equip(p)
        with self.assertRaises(ValueError):self.server.install(PlayerArmorModule(self.vitals,self.inventory))
        await a.barrier();await asyncio.sleep(.02)
        tasks={t for t in asyncio.all_tasks() if not t.done()}
        await asyncio.sleep(.04)
        self.assertEqual({t for t in asyncio.all_tasks() if not t.done()},tasks)
        self.assertTrue(await self.damage(p,4))
        await self.armor_handle.aclose()
        self.assertIsNone(getattr(self.vitals,'_armor_service',None))
        self.assertEqual(self.vitals.get(p).last_damage,0)
        self.assertFalse(self.armor._active)
        other=PlayerArmorModule(self.vitals,self.inventory);self.server.install(other)
        await self.provider.aclose()
        self.assertFalse(other._active)
