import hashlib
import unittest
from unittest.mock import patch

from mcserver.modules.inventory import PlayerInventory
from mcserver.game_data import game_data
from mcserver.modules.pick_item import block_stack, select_stack
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ItemStack, PickEntity, write_position
import test_durability as fixtures


class PickInventoryTests(unittest.TestCase):
    def test_all_block_states_match_native_clone_stack_with_and_without_data(self):
        digest = hashlib.sha256()
        data = game_data()
        for state in range(len(data.flags)):
            row = [str(state)]
            for rich in (False,True):
                item = block_stack(data,state,rich)
                value = '0' if item is None else str(item.item_id)
                if item is not None:
                    self.assertEqual(item.count,1)
                    self.assertTrue(data.valid_item(item))
                    for prop,text in item.block_state.items():value += ','+prop+'='+text
                row.append(value)
            digest.update((' '.join(row)+'\n').encode())
        # Ordered stdout rows from PickBlockProbe with the pinned 26.1 JAR.
        self.assertEqual(digest.hexdigest(),'50b415bd5a53ef97613e164de662828891f27820b4c70ed951f5883bc1496679')

    def test_native_packet_id_multibyte_entity_id_and_include_data(self):
        reader = PacketReader(bytes.fromhex('ac 02 01'))
        self.assertEqual(PickEntity.ID,0x25)
        self.assertEqual(PickEntity.read(reader),PickEntity(300,True))
        self.assertEqual(reader.remaining(),0)

    def test_storage_match_preserves_count_uses_wrapped_empty_hotbar_slot(self):
        inv = PlayerInventory()
        inv.selected = 8
        inv.slots[44] = ItemStack(2)
        inv.slots[9] = ItemStack(1,15)
        self.assertTrue(select_stack(inv,ItemStack(1),True))
        self.assertEqual((inv.selected,inv.held,inv.slots[9]),(0,ItemStack(1,15),None))
        self.assertEqual(inv.slots[44],ItemStack(2))

    def test_full_hotbar_protects_enchanted_stack_and_moves_displaced_stack(self):
        inv = PlayerInventory()
        inv.selected = 8
        inv.slots[36:45] = [ItemStack(1,4)]*9
        inv.slots[44] = ItemStack(1).with_enchantments({'unbreaking':1})
        select_stack(inv,ItemStack(2),True)
        self.assertEqual((inv.selected,inv.held,inv.slots[9]),(0,ItemStack(2),ItemStack(1,4)))
        self.assertTrue(inv.slots[44].enchantments)

    def test_only_matching_components_and_native_main_inventory_are_selected(self):
        inv = PlayerInventory()
        inv.slots[36] = ItemStack(1).with_damage(1)
        inv.slots[45] = inv.slots[1] = ItemStack(1)
        self.assertFalse(select_stack(inv,ItemStack(1),False))
        self.assertEqual(inv.held.damage,1)
        inv.slots[42] = ItemStack(1,3)
        inv.slots[9] = ItemStack(1,7)
        self.assertFalse(select_stack(inv,ItemStack(1),True))
        self.assertEqual((inv.selected,inv.held.count,inv.state),(6,3,0))


class PickTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WeaponWearTCPTests.asyncSetUp
    asyncTearDown = fixtures.WeaponWearTCPTests.asyncTearDown
    client = fixtures.WeaponWearTCPTests.client
    player = fixtures.WeaponWearTCPTests.player
    async def pick(self,c,identity,include=False):
        start = len(c.packets)
        await c.send(0x25,PacketWriter().write_varint(identity).write_bool(include).getvalue())
        await c.barrier()
        return [PacketReader(body).read_varint() for name,body in c.packets[start:] if name=='held_item_slot']

    async def test_creative_picks_spawn_egg_and_armor_stand_in_empty_slots(self):
        c = await self.client('CreativeA')
        p = self.player(c)
        inv = self.inventory.inventories[p]
        for name,item,include in [('zombie','zombie_spawn_egg',True),('armor_stand','armor_stand',False)]:
            mob = await self.entities.spawn(self.world,name,(2.5,64.,.5))
            self.assertTrue(await self.pick(c,mob.entity_id,include))
            self.assertEqual(inv.held,self.inventory.item(item))

    async def test_survival_missing_egg_echoes_slot_then_moves_owned_stack(self):
        c = await self.client()
        p = self.player(c)
        mob = await self.entities.spawn(self.world,'pig',(3.,64.,.5))
        inv = self.inventory.inventories[p]
        slots = tuple(inv.slots)
        self.assertEqual(await self.pick(c,mob.entity_id),[inv.selected])
        self.assertEqual(tuple(inv.slots),slots)
        eggs = self.inventory.item('pig_spawn_egg',4)
        await self.inventory.set_item(p,9,eggs)
        await self.pick(c,mob.entity_id)
        self.assertEqual(inv.held,eggs)
        self.assertIsNone(inv.slots[9])

    async def test_out_of_reach_unknown_removed_and_unacknowledged_targets(self):
        c = await self.client('CreativeB')
        p = self.player(c)
        inv = self.inventory.inventories[p]
        before = tuple(inv.slots)
        mob = await self.entities.spawn(self.world,'zombie',(p.position[0]+10,64.,p.position[2]))
        self.assertFalse(await self.pick(c,mob.entity_id))
        self.assertFalse(await self.pick(c,20000))
        await self.entities.move(mob,(p.position[0]+2,64.,p.position[2]))
        with patch.object(type(p),'has_chunk',return_value=False):
            self.assertFalse(await self.pick(c,mob.entity_id))
        await self.entities.remove(mob)
        self.assertFalse(await self.pick(c,mob.entity_id))
        self.assertEqual(tuple(inv.slots),before)

    async def test_entity_eye_to_box_strict_boundary_and_no_egg_type(self):
        c = await self.client()
        p = self.player(c)
        # Armor stand has exact width 0.5. Native survival tolerance is 3+3.
        x,y,z = p.position
        mob = await self.entities.spawn(self.world,'armor_stand',(x+6.25,y,z))
        self.assertFalse(await self.pick(c,mob.entity_id))
        await self.entities.move(mob,(x+6.249,y,z))
        self.assertEqual(await self.pick(c,mob.entity_id),[0])
        giant = await self.entities.spawn(self.world,'giant',(x+2,y,z))
        self.assertFalse(await self.pick(c,giant.entity_id))

    async def test_block_pick_creates_one_then_reuses_owned_stack(self):
        c = await self.client('CreativeC')
        p = self.player(c)
        inv = self.inventory.inventories[p]
        pos = (2,65,1)
        diamond = self.inventory.item('diamond_block')
        from mcserver.interaction_data import interaction_data
        self.world.set_block(*pos,interaction_data().by_name['diamond_block'].default)
        payload = PacketWriter()
        write_position(payload,pos)
        payload.write_bool(False)
        await c.send(0x24,payload.getvalue())
        await c.barrier()
        self.assertEqual(inv.held,diamond)
        await self.inventory.set_item(p,36+inv.selected,None)
        await self.inventory.set_item(p,9,diamond.with_count(7))
        await c.send(0x24,payload.getvalue())
        await c.barrier()
        self.assertEqual(inv.held,diamond.with_count(7))
        self.assertIsNone(inv.slots[9])

    async def test_ctrl_pick_hive_preserves_honey_only_in_creative(self):
        from mcserver.interaction_data import interaction_data
        pos = (2,65,1)
        self.world.set_block(*pos,interaction_data().by_name['beehive'].state(honey_level=5))
        payload = PacketWriter()
        write_position(payload,pos)
        payload.write_bool(True)
        for username in ('CreativeBee','Alpha'):
            c = await self.client(username)
            p = self.player(c)
            if p.game_mode==0:await self.inventory.set_item(p,9,self.inventory.item('beehive',3))
            await c.send(0x24,payload.getvalue())
            await c.barrier()
            held = self.inventory.inventories[p].held
            self.assertEqual(held.block_state,{'honey_level':'5'} if p.game_mode==1 else {})
            self.assertEqual(held.count,1 if p.game_mode==1 else 3)
