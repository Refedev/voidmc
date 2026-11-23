import struct
import unittest

from mcserver import PlayerDamageEvent
from mcserver.enchantments import landing_data,read_enchantments
from mcserver.modules.armor_enchantments import ArmorEnchantmentsModule,magic_absorb
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import SetCreativeSlot
from test_vitals import health
import test_player_motion_tcp as fixtures


class LandingTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.PlayerMotionTCPTests.asyncSetUp(self)
        self.handle.uninstall()
        self.effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(self.effects)
        self.motion=PlayerMotionModule(self.vitals,effects=self.effects);self.handle=self.server.install(self.motion)
        self.inventory=PlayerInventoryModule(creative_starter=False);self.server.install(self.inventory)
        self.armor=ArmorEnchantmentsModule(self.vitals,self.inventory);self.server.install(self.armor)
    asyncTearDown=fixtures.PlayerMotionTCPTests.asyncTearDown
    client=fixtures.PlayerMotionTCPTests.client
    move=fixtures.PlayerMotionTCPTests.move

    async def test_jump_boost_and_feather_falling_combine_on_wire_landing(self):
        c,p=await self.client((.5,72.,.5))
        await self.effects.apply(p,'jump_boost',1,200)
        await self.inventory.set_item(p,8,self.inventory.item('diamond_boots',enchantments={'feather_falling':4}))
        await c.barrier();start=len(c.packets);await self.move(c,(.5,64.,.5));await c.barrier()
        expected=20.-magic_absorb(3.,12.)
        self.assertAlmostEqual(self.vitals.get(p).health,expected)
        self.assertAlmostEqual(health(await c.until('update_health',start=start))[0],expected,places=5)

    async def test_hay_landing_health_uses_native_multiplier(self):
        state=self.motion._solvers['standing'].data.by_name['hay_block'].default
        self.world.set_block(0,63,0,state);c,p=await self.client((.5,72.,.5));start=len(c.packets)
        await self.move(c,(.5,64.,.5));await c.barrier()
        self.assertEqual(self.vitals.get(p).health,19.)
        self.assertEqual(health(await c.until('update_health',start=start))[0],19.)

    async def test_bed_scales_distance_and_slime_accepts_client_bounce(self):
        data=self.motion._solvers['standing'].data;bed=data.by_name['red_bed'].default
        self.world.set_block(0,63,0,bed);top=63+max(b[4] for b in data.boxes(bed))
        c,p=await self.client((.5,top+8.,.5));await self.move(c,(.5,top,.5));await c.barrier()
        self.assertEqual(self.vitals.get(p).health,19.)
        self.world.set_block(0,63,0,data.by_name['slime_block'].default)
        await p.teleport(.5,72.,.5);body=await c.until('position',start=len(c.packets))
        r=PacketReader(body);await c.send(0,PacketWriter().write_varint(r.read_varint()).getvalue())
        await self.move(c,(.5,64.,.5));await self.move(c,(.5,65.,.5));await c.barrier()
        self.assertEqual(p.position,(.5,65.,.5));self.assertEqual(self.vitals.get(p).health,19.)
        self.assertEqual(self.motion.fall_distance(p),0.)

    async def test_creative_upload_keeps_native_enchantment_component_on_server_and_echo(self):
        c,p=await self.client(mode=1)
        item=self.inventory.item('diamond_boots',enchantments={'feather_falling':4});payload=item._component(13)
        w=PacketWriter().write_short(8).write_varint(1).write_varint(item.item_id).write_varint(1).write_varint(0)
        w.write_varint(13).write_varint(len(payload)).write_bytes(payload)
        start=len(c.packets);await c.send(SetCreativeSlot.ID,w.getvalue());await c.barrier()
        self.assertEqual(self.inventory.inventories[p].slots[8],item)
        # Native outbound ContainerSlot components are not length-prefixed.
        r=PacketReader(await c.until('set_slot',start=start))
        self.assertEqual(r.read_varint(),0);self.assertEqual(r.read_varint(),self.inventory.inventories[p].state)
        self.assertEqual(r.read_short(),8);self.assertEqual(r.read_varint(),1);self.assertEqual(r.read_varint(),item.item_id)
        self.assertEqual((r.read_varint(),r.read_varint(),r.read_varint()),(1,0,13))
        self.assertEqual(read_enchantments(r.read_rest()),item.enchantments)

    async def test_upward_dripstone_tip_uses_stalagmite_registry_damage_source(self):
        data=self.motion._solvers['standing'].data;tip=data.by_name['pointed_dripstone'].state(vertical_direction='up',thickness='tip',waterlogged=False)
        self.world.set_block(0,63,0,tip);top=63+max(b[4] for b in data.boxes(tip))
        c,p=await self.client((.5,top+6.,.5));start=len(c.packets)
        await self.move(c,(.5,top,.5));await c.barrier()
        self.assertEqual(self.vitals.get(p).health,9.)
        r=PacketReader(await c.until('damage_event',start=start))
        self.assertEqual(r.read_varint(),p.entity_id)
        self.assertEqual(r.read_varint(),self.server.registries.index_of('minecraft:damage_type','minecraft:stalagmite'))

    async def test_damage_callback_changes_armor_before_final_enchantment_commit(self):
        c,p=await self.client((.5,72.,.5));item=self.inventory.item('diamond_boots',enchantments={'feather_falling':4})
        async def equip(event):await self.inventory.set_item(p,8,item)
        self.server.events.on(PlayerDamageEvent,equip)
        await self.move(c,(.5,64.,.5));await c.barrier()
        self.assertAlmostEqual(self.vitals.get(p).health,20.-magic_absorb(5.,12.))
