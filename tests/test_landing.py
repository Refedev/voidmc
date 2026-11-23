import asyncio
import json
from pathlib import Path
import struct
import unittest

from mcserver import PlayerDamageEvent,PacketReceiveEvent
from mcserver.enchantments import landing_data,read_enchantments
from mcserver.game_data import game_data
from mcserver.modules.armor_enchantments import ArmorEnchantmentsModule,magic_absorb,f32
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.protocol.buffer import PacketReader,PacketWriter,ProtocolError
from mcserver.protocol.packets.gameplay import ItemStack,read_untrusted_slot,PlayerInput
from mcserver.world.landing import landing_damage,supporting_block
from mcserver.world.player_collision import PlayerCollision
import test_player_motion as motion_fixtures
from test_living_physics import World


def stack(name,ench=()):return ItemStack(game_data().item_id(name)).with_enchantments(ench)


class EnchantmentCodecTests(unittest.TestCase):
    def test_component_id_and_payload_match_native_registry_codec_probes(self):
        data=landing_data();self.assertEqual(data['enchantments_component_id'],13)
        for row in data['codec_fixtures']:
            identity=row['registry_order'].index(row['name']);item=stack('diamond_boots',((identity,row['level']),))
            self.assertEqual(item._component(13),bytes.fromhex(row['hex']))
            self.assertEqual(read_enchantments(bytes.fromhex(row['hex'])),((identity,4),))

    def test_named_enchantments_use_the_sent_registry_and_canonical_order(self):
        names=landing_data()['enchantment_registry'];item=stack('diamond_boots',{'protection':4,'feather_falling':4})
        self.assertEqual(item.enchantments,tuple(sorted(((names.index('minecraft:protection'),4),(names.index('minecraft:feather_falling'),4)))))
        self.assertEqual(item,stack('diamond_boots',{'minecraft:feather_falling':4,'minecraft:protection':4}))
        self.assertTrue(game_data().valid_item(item));self.assertEqual(len(names),43)

    def test_untrusted_length_prefixed_component_is_preserved_and_normalized(self):
        item=stack('diamond_boots',{'feather_falling':4}).with_damage(7)
        payload=item._component(13)
        w=PacketWriter().write_varint(1).write_varint(item.item_id).write_varint(2).write_varint(0)
        w.write_varint(13).write_varint(len(payload)).write_bytes(payload).write_varint(3).write_varint(1).write_bytes(b'\7')
        r=PacketReader(w.getvalue());self.assertEqual(read_untrusted_slot(r),item);self.assertFalse(r.remaining())

    def test_zero_level_removes_component_and_invalid_levels_ids_duplicates_reject(self):
        item=stack('diamond_boots',{'feather_falling':0});self.assertFalse(item.components)
        for entries in ({'feather_falling':256},{'feather_falling':-1},{'feather_falling':True},((0,1),(0,2)),{999:1},{'missing':2}):
            with self.assertRaises(ValueError):stack('diamond_boots',entries)

    def test_untrusted_malformed_enchantment_payload_is_rejected(self):
        for data in (b'\xff\xff\xff\xff\x0f',b'\x2c',b'\x01\x2b\x01',b'\1\0\x80\2',b'\2\0\1\0\2',b'\1\0\1\0',b'\1'):
            with self.subTest(data=data):
                with self.assertRaises(ProtocolError):read_enchantments(data)

    def test_canonical_item_validation_rejects_raw_unsorted_or_duplicate_payloads(self):
        item=stack('diamond_boots')
        for payload in (b'\2\1\1\0\1',b'\2\0\1\0\1',b'\0',b'\1\0\1\0'):
            self.assertFalse(game_data().valid_item(ItemStack(item.item_id,1,((13,payload),))))

    def test_enchantments_survive_stack_count_damage_and_same_item_semantics(self):
        a=stack('diamond_boots',{'feather_falling':4});b=a.with_damage(2)
        self.assertEqual(a.enchantments,b.enchantments);self.assertFalse(a.same_item(b))
        self.assertEqual(a.with_count(2).enchantments,a.enchantments)

    def test_native_magic_absorption_fixtures_include_the_twenty_point_cap(self):
        for amount,points,expected in landing_data()['magic_absorb_fixtures']:
            self.assertEqual(magic_absorb(amount,points),f32(expected))


class LandingGeometryTests(unittest.TestCase):
    def setUp(self):self.solver=PlayerCollision(.6,1.8);self.data=self.solver.data

    def test_hay_and_honey_multiply_damage_after_safe_distance(self):
        for name in ('hay_block','honey_block'):
            self.assertEqual(landing_damage(self.data,self.data.by_name[name].default,18.,3.,1.),(3,'minecraft:fall'))

    def test_bed_halves_distance_before_subtracting_safe_distance(self):
        bed=self.data.by_name['red_bed'].default
        self.assertEqual(landing_damage(self.data,bed,18.,3.,1.),(6,'minecraft:fall'))

    def test_slime_fall_on_has_no_damage_in_target_26_1(self):
        self.assertEqual(landing_damage(self.data,self.data.by_name['slime_block'].default,200.,3.,1.),(0,'minecraft:fall'))

    def test_only_upward_dripstone_tip_has_stalagmite_damage(self):
        block=self.data.by_name['pointed_dripstone']
        tip=block.state(vertical_direction='up',thickness='tip',waterlogged=False)
        self.assertEqual(landing_damage(self.data,tip,6.,3.,1.),(11,'minecraft:stalagmite'))
        for state in (block.state(tip,vertical_direction='down'),block.state(tip,thickness='base')):
            self.assertEqual(landing_damage(self.data,state,6.,3.,1.),(3,'minecraft:fall'))

    def test_fractional_honey_and_bed_support_uses_shape_top(self):
        for name in ('honey_block','red_bed'):
            state=self.data.by_name[name].default;top=max(box[4] for box in self.data.boxes(state))
            self.assertEqual(supporting_block(self.solver,World([((0,64,0),state)]),(.5,64+top,.5)),((0,64,0),state))

    def test_support_can_be_under_footprint_when_player_center_is_outside(self):
        self.assertEqual(supporting_block(self.solver,World([((0,63,0),1)]),(1.1,64.,.5)),((0,63,0),1))

    def test_equal_distance_support_uses_greater_native_y_z_x_order(self):
        self.assertEqual(supporting_block(self.solver,World([((-1,63,0),1),((0,63,0),1)]),(0.,64.,.5))[0],(0,63,0))

    def test_empty_support_and_budgeted_path_leave_no_retained_voxels(self):
        self.assertIsNone(supporting_block(self.solver,World(),(.5,64.,.5)))
        self.assertFalse(hasattr(self.solver,'cache'))


class LandingModuleTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=motion_fixtures.PlayerMotionTests.asyncSetUp
    asyncTearDown=motion_fixtures.PlayerMotionTests.asyncTearDown
    player=motion_fixtures.PlayerMotionTests.player
    move=motion_fixtures.PlayerMotionTests.move
    ack=motion_fixtures.PlayerMotionTests.ack

    async def effects(self,attributes=None):
        self.handle.uninstall();effects=StatusEffectsModule(self.vitals,auto_tick=False);self.effects_handle=self.server.install(effects)
        self.module=PlayerMotionModule(self.vitals,effects=effects,attributes=attributes);self.handle=self.server.install(self.module)
        return effects

    async def armor(self):
        self.inventory=PlayerInventoryModule(creative_starter=False);self.inventory_handle=self.server.install(self.inventory)
        armor=ArmorEnchantmentsModule(self.vitals,self.inventory);self.armor_handle=self.server.install(armor);return armor

    async def test_special_landing_blocks_change_real_health(self):
        for name,distance,damage in (('hay_block',8.,1),('honey_block',8.,1),('red_bed',8.,1),('slime_block',8.,0)):
            state=self.module._solvers['standing'].data.by_name[name].default
            top=max(box[4] for box in self.module._solvers['standing'].data.boxes(state))
            self.world.set_block(0,63,0,state);target=63+top
            player=await self.player((.5,target+distance,.5));await self.move(player,(.5,target,.5))
            self.assertEqual(self.vitals.get(player).health,20-damage,name)

    async def test_crouching_on_slime_still_uses_target_no_damage_fall_on(self):
        self.world.set_block(0,63,0,self.module._solvers['standing'].data.by_name['slime_block'].default)
        p=await self.player((.5,72.,.5));self.module.on_input(PacketReceiveEvent(p.connection,PlayerInput(32)))
        await self.move(p,(.5,64.,.5));self.assertEqual(self.vitals.get(p).health,20.)

    async def test_special_block_replacement_during_damage_hook_invalidates_amount(self):
        p=await self.player((.5,70.,.5))
        self.server.events.on(PlayerDamageEvent,lambda e:self.world.set_block(0,63,0,self.module._solvers['standing'].data.by_name['slime_block'].default))
        await self.move(p,(.5,64.,.5));self.assertEqual(self.vitals.get(p).health,20.)

    async def test_jump_boost_effect_level_and_expiry_change_safe_distance(self):
        effects=await self.effects();p=await self.player((.5,70.,.5))
        await effects.apply(p,'jump_boost',1,20);self.assertEqual(self.module.fall_attributes(p),(5.,1.))
        self.clock.advance(2.);self.assertEqual(self.module.fall_attributes(p),(3.,1.))
        await self.move(p,(.5,64.,.5));self.assertEqual(self.vitals.get(p).health,17.)

    async def test_active_jump_boost_reduces_landing_health_loss(self):
        effects=await self.effects();p=await self.player((.5,70.,.5));await effects.apply(p,'jump_boost',1,200)
        await self.move(p,(.5,64.,.5));self.assertEqual(self.vitals.get(p).health,19.)

    async def test_effect_changed_during_damage_hook_invalidates_prepared_fall(self):
        effects=await self.effects();p=await self.player((.5,70.,.5))
        async def change(event):await effects.apply(p,'jump_boost',1,200)
        self.server.events.on(PlayerDamageEvent,change)
        await self.move(p,(.5,64.,.5));self.assertEqual(self.vitals.get(p).health,20.)

    async def test_pure_attribute_resolver_has_native_limits_and_jump_boost_clamp(self):
        values=[1024.,.5];effects=await self.effects(lambda p:values);p=await self.player()
        await effects.apply(p,'jump_boost',1,200);self.assertEqual(self.module.fall_attributes(p),(1024.,.5))
        for bad in ((1025.,1.),(3.,101.),(3.,float('nan')),(3.,)):
            values[:]=bad
            with self.assertRaises(ValueError):self.module.fall_attributes(p)

    async def test_provider_removal_closes_motion_and_does_not_create_idle_tasks(self):
        effects=await self.effects();p=await self.player();before=set(asyncio.all_tasks())
        self.assertEqual(self.module.fall_attributes(p),(3.,1.));self.assertEqual(before,set(asyncio.all_tasks()))
        await self.effects_handle.aclose();self.assertFalse(self.module._active)

    async def test_feather_falling_reduces_fall_but_not_generic_damage(self):
        armor=await self.armor();p=await self.player()
        await self.inventory.set_item(p,8,stack('diamond_boots',{'feather_falling':4}))
        self.assertEqual(armor.modify_damage(p,17.,'minecraft:fall'),f32(8.84))
        self.assertEqual(armor.modify_damage(p,17.,'minecraft:generic'),17.)

    async def test_protection_and_feather_falling_stack_to_native_cap(self):
        armor=await self.armor();p=await self.player()
        for slot,name in ((8,'diamond_boots'),(7,'diamond_leggings'),(6,'diamond_chestplate'),(5,'diamond_helmet')):
            await self.inventory.set_item(p,slot,stack(name,{'protection':4,'feather_falling':4}))
        self.assertEqual(armor.modify_damage(p,17.,'minecraft:stalagmite'),f32(3.3999999))
        self.assertEqual(armor.modify_damage(p,17.,'minecraft:generic'),magic_absorb(17.,16))

    async def test_hand_enchantment_and_bypass_tags_do_not_reduce_damage(self):
        armor=await self.armor();p=await self.player()
        await self.inventory.set_item(p,36,stack('diamond_boots',{'feather_falling':4,'protection':4}))
        self.assertEqual(armor.modify_damage(p,17.,'minecraft:fall'),17.)
        await self.inventory.set_item(p,8,stack('diamond_boots',{'protection':4}))
        self.assertEqual(armor.modify_damage(p,17.,'minecraft:out_of_world'),17.)

    async def test_enchantment_modifier_runs_after_lower_priority_custom_modifier(self):
        await self.armor();p=await self.player();await self.inventory.set_item(p,8,stack('diamond_boots',{'feather_falling':4}))
        # Register after armor: priority still orders this additive step first.
        remove=self.vitals.add_damage_modifier(lambda p,a,k:a+1,priority=0)
        await self.vitals.damage(p,16.,damage_type='minecraft:fall')
        self.assertEqual(self.vitals.get(p).health,20.-f32(8.84));remove()

    async def test_removing_inventory_removes_only_armor_enchantment_policy(self):
        armor=await self.armor();p=await self.player();await self.inventory_handle.aclose()
        self.assertFalse(armor._active);self.assertTrue(self.module._active)
        self.assertFalse(hasattr(self.vitals,'_armor_enchantments'))

    async def test_duplicate_armor_policy_cannot_replace_the_existing_owner(self):
        armor=await self.armor()
        with self.assertRaises(ValueError):self.server.install(ArmorEnchantmentsModule(self.vitals,self.inventory))
        self.assertIs(self.vitals._armor_enchantments,armor)
