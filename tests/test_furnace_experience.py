import asyncio
import random
import unittest
from unittest.mock import patch

from mcserver import Server,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent,ExperienceAwardEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.experience import ExperienceModule
from mcserver.protocol.packets.gameplay import ContainerClick,PlayerDigging,UseItemOn,CloseContainer
from mcserver.protocol.packets.crafting import CraftRecipeRequest
from mcserver.protocol.state import State
from test_survival import Clock,Writer


class FurnaceExperienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.clock=Clock();self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.creative=CreativeModule(inventory=self.inventory);self.server.install(self.creative)
        self.items=ItemEntitiesModule(self.inventory,auto_tick=False,physics=False,clock=self.clock);self.server.install(self.items)
        self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.xp=ExperienceModule(self.vitals,auto_tick=False,physics=False,clock=self.clock,rng=random.Random(3))
        self.xh=self.server.install(self.xp)
        self.processing=ProcessingModule(self.inventory,experience=self.xp,auto_tick=False,clock=self.clock)
        self.ph=self.server.install(self.processing);self.machine=self.processing.create()
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='ForgeXP';c.uuid=offline_uuid(c.username);c.entity_id=self.server.next_entity_id()
        h=c.play;h.instance=self.world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.player=h.player;self.world.players.add(self.player);await self.server.events.emit(PlayerJoinEvent(self.player))
        self.inv=self.inventory.inventories[self.player]
    async def asyncTearDown(self):
        await self.server.shutdown();self.assertFalse(self.xp._prepared);self.assertEqual(self.xp.reserved_count,0)
        self.assertEqual(self.items.reserved_count,0)
    def item(self,name,count=1):return self.inventory.item(name,count)
    async def cook(self,count=4):
        await self.processing.set_item(self.machine,0,self.item('raw_iron',count))
        await self.processing.set_item(self.machine,1,self.item('coal'))
        self.clock.now=self.processing.origin+count*10.;await self.processing.queue.step()
        self.assertIsNone(self.processing.queue.error);self.assertEqual(self.machine.items[2],self.item('iron_ingot',count))
        self.assertEqual(sum(self.machine.used_recipes.values()),count)
    async def click(self,button=0,mode=0):
        s=self.processing._sessions[self.player]
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,ContainerClick(s.window,s.state,2,button,mode)))
    async def anchor(self):
        block=self.processing.data.by_name['furnace'];pos=(2,64,0)
        self.world.set_block(*pos,block.default);self.machine.anchor=(self.world,*pos);self.machine.block_name='furnace'
        self.processing._blocks[self.machine.anchor]=self.machine;self.processing._refresh_watchers()
        return pos,block.default
    async def break_block(self,pos):
        self.player.game_mode=1;await self.processing.close_player(self.player)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,PlayerDigging(0,pos,1,1)))
    def total_orb_xp(self):return sum(orb.value*orb.count for orb in self.xp.orbs)
    async def test_partial_output_take_awards_all_stored_recipe_credit_as_orbs_once(self):
        await self.cook();await self.processing.open(self.player,self.machine)
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.click(button=1)
        self.assertEqual(self.inv.cursor,self.item('iron_ingot',2));self.assertEqual(self.machine.items[2],self.item('iron_ingot',2))
        self.assertFalse(self.machine.used_recipes);self.assertEqual(self.total_orb_xp(),3)
        self.assertEqual(self.vitals.get(self.player).experience,0)
        await self.click();self.assertEqual(self.total_orb_xp(),3)
        for orb in self.xp.orbs:await self.xp.pickup(self.player,orb)
        self.assertEqual(self.vitals.get(self.player).experience,3)
    async def test_shift_claims_native_credit_without_direct_xp_grant(self):
        await self.cook(count=1);await self.processing.open(self.player,self.machine)
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.click(mode=1)
        self.assertIn(self.item('iron_ingot'),self.inv.slots);self.assertEqual(self.total_orb_xp(),1)
        self.assertEqual(self.vitals.get(self.player).experience,0)
    async def test_throw_drop_and_xp_capacity_are_reserved_or_aborted_together(self):
        await self.cook(count=1);await self.processing.open(self.player,self.machine);self.xp.max_items=0
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.click(mode=4)
        self.assertEqual(self.machine.items[2],self.item('iron_ingot'));self.assertTrue(self.machine.used_recipes)
        self.assertFalse(self.items.items);self.assertEqual(self.items.reserved_count,0)
        self.xp.max_items=1024
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.click(mode=4)
        self.assertIsNone(self.machine.items[2]);self.assertFalse(self.machine.used_recipes)
        self.assertEqual(self.total_orb_xp(),1);self.assertEqual(len(self.items.items),1)
    async def test_capacity_or_award_cancellation_preserves_output_and_credit(self):
        await self.cook();await self.processing.open(self.player,self.machine);before=self.machine.items
        self.xp.max_items=0
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.click()
        self.assertEqual(self.machine.items,before);self.assertIsNone(self.inv.cursor);self.assertTrue(self.machine.used_recipes)
        self.xp.max_items=1024;remove=self.server.events.on(ExperienceAwardEvent,lambda e:setattr(e,'cancelled',True))
        await self.click();remove();self.assertEqual(self.machine.items,before);self.assertTrue(self.machine.used_recipes)
    async def test_changed_credit_inside_prepare_cannot_pay_old_snapshot(self):
        await self.cook();await self.processing.open(self.player,self.machine);key=next(iter(self.machine.used_recipes))
        def change(event):self.machine.used_recipes[key]+=1
        self.server.events.on(ExperienceAwardEvent,change);await self.click()
        self.assertEqual(self.machine.used_recipes[key],5);self.assertIsNone(self.inv.cursor);self.assertFalse(self.xp.orbs)
    async def test_screen_switch_during_award_aborts_both_material_and_xp_transactions(self):
        await self.cook();await self.processing.open(self.player,self.machine)
        self.server.events.on(ExperienceAwardEvent,lambda e:self.processing.close_player(self.player))
        await self.click();self.assertEqual(self.machine.items[2],self.item('iron_ingot',4))
        self.assertTrue(self.machine.used_recipes);self.assertFalse(self.xp.orbs);self.assertIsNone(self.inv.cursor)
    async def test_book_autofill_output_return_does_not_claim_furnace_credit(self):
        await self.cook();await self.processing.open(self.player,self.machine)
        recipe=self.processing.processing.by_name('gold_ingot_from_smelting_raw_gold');s=self.processing._sessions[self.player]
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,CraftRecipeRequest(s.window,1030+recipe.index,False)))
        self.assertIsNone(self.machine.items[2]);self.assertIn(self.item('iron_ingot',4),self.inv.slots)
        self.assertTrue(self.machine.used_recipes);self.assertFalse(self.xp.orbs)
    async def test_native_break_commits_contents_and_credit_despite_shared_revision_change(self):
        pos,old=await self.anchor();await self.cook();self.player.game_mode=1
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.break_block(pos)
        self.assertEqual(self.world.get_block(*pos),0);self.assertFalse(self.machine.used_recipes)
        self.assertNotIn(self.machine,self.processing._containers);self.assertEqual(self.total_orb_xp(),3)
        self.assertEqual(sum(item.stack.count for item in self.items.items if item.stack.item_id==self.item('iron_ingot').item_id),4)
    async def test_break_xp_budget_failure_preserves_block_contents_and_all_reservations(self):
        pos,old=await self.anchor();await self.cook();before=self.machine.items;self.xp.max_items=0
        with patch.object(self.xp.rng,'getrandbits',return_value=0):await self.break_block(pos)
        self.assertEqual(self.world.get_block(*pos),self.processing.data.by_name['furnace'].state(old,lit=True))
        self.assertEqual(self.machine.items,before);self.assertTrue(self.machine.used_recipes)
        self.assertFalse(self.items.items);self.assertFalse(self.xp.orbs)
    async def test_explicit_claim_at_block_center_and_recipe_awards_keep_native_split_boundaries(self):
        pos,old=await self.anchor()
        iron=self.processing.processing.by_name('iron_ingot_from_smelting_raw_iron')
        self.machine.used_recipes[iron.index]=3
        original=self.xp.rng.getrandbits
        with patch.object(self.xp.rng,'getrandbits',side_effect=lambda n:0x00ffffff if n==24 else original(n)):
            amount=await self.processing.claim_experience(self.machine)
        self.assertEqual(amount,2);self.assertEqual(self.total_orb_xp(),2)
        self.assertTrue(all(orb.position==(2.5,64.5,.5) for orb in self.xp.orbs))
        self.assertFalse(self.machine.used_recipes)
    async def test_uninstalled_xp_policy_keeps_credit_without_blocking_output(self):
        await self.cook();await self.processing.open(self.player,self.machine);await self.xh.aclose()
        await self.click();self.assertEqual(self.inv.cursor,self.item('iron_ingot',4));self.assertTrue(self.machine.used_recipes)

    async def test_multiple_recipe_credits_are_split_per_recipe_before_native_award(self):
        iron=self.processing.processing.by_name('iron_ingot_from_smelting_raw_iron')
        gold=self.processing.processing.by_name('gold_ingot_from_smelting_raw_gold')
        self.machine.used_recipes.update({iron.index:3,gold.index:1})
        original=self.xp.rng.getrandbits
        with patch.object(self.xp.rng,'getrandbits',side_effect=lambda n:0xffffff if n==24 else original(n)):
            amount=await self.processing.claim_experience(self.machine,self.player)
        self.assertEqual(amount,3);self.assertTrue(all(orb.value==1 for orb in self.xp.orbs))
        self.assertEqual(sum(orb.count for orb in self.xp.orbs),3)
