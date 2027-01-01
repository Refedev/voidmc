import asyncio
import random
import unittest
from unittest.mock import patch

from mcserver import (Server,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent,ItemUseStartEvent,
    ItemConsumeEvent,PlayerConsumedEvent,ItemDropEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.food import FoodModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.crafting import CraftingModule
from mcserver.protocol.state import State
from mcserver.protocol.packets.gameplay import UseItem,PlayerDigging,SelectHotbar,ItemStack,SetPlayerInventorySlot
from mcserver.protocol.packets.entities import EntityMetadata
from mcserver.protocol.packets.vitals import EntityStatus
from test_survival import Clock,Writer


class FoodTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.clock=Clock();self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(self.effects)
        self.food=FoodModule(self.inventory,self.vitals,effects=self.effects,auto_tick=False,rng=random.Random(1))
        self.handle=self.server.install(self.food);self.seq=0
        self.connection=Connection(self.server,asyncio.StreamReader(),Writer());self.connection.set_state(State.PLAY)
        c=self.connection;c.username='Player';c.uuid=offline_uuid('Player');c.entity_id=self.server.next_entity_id()
        h=c.play;h.instance=self.world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.player=h.player;self.world.players.add(self.player);await self.server.events.emit(PlayerJoinEvent(self.player))
        self.inv=self.inventory.inventories[self.player];await self.vitals.set_food(self.player,14,0.)
    async def asyncTearDown(self):
        await self.server.shutdown();self.assertFalse(self.food.queue.slots);self.assertFalse(self.food._dirty)
    async def equip(self,name='apple',count=2,hand=0,item=None):
        item=self.inventory.item(name,count) if item is None else item
        await self.inventory.set_item(self.player,45 if hand else 36+self.inv.selected,item)
        return item
    async def send(self,packet):return await self.server.events.emit(PacketReceiveEvent(self.connection,packet))
    async def begin(self,hand=0):
        self.seq+=1;return await self.send(UseItem(hand,self.seq,0.,0.))
    async def step(self,seconds=1.601):self.clock.advance(seconds);await self.food.queue.step()
    async def test_full_effect_store_preserves_drink_and_next_meal(self):
        self.effects.max_effects=1
        await self.effects.apply(self.player,'night_vision',0,-1)
        potion=await self.equip(item=self.inventory.item('potion').with_potion('swiftness'))
        self.assertTrue(await self.food.begin(self.player))
        await self.step()
        self.assertIsNone(self.food.queue.error)
        self.assertEqual(self.inv.held,potion)
        self.assertFalse(self.food.queue.slots or self.food._uses)
        self.assertEqual(self.effects.level(self.player,'speed'),0)
        self.assertEqual(self.effects._prepared,0)
        await self.equip()
        self.assertTrue(await self.food.begin(self.player))
        await self.step()
        self.assertEqual(self.inv.held.count,1)

    async def test_invalid_potion_does_not_reserve_or_consume(self):
        from mcserver.potions import POTION_CONTENTS
        raw=bytes.fromhex('00 00 01 00 00 fe ff ff ff 0f 00 01 01 00 00')
        item=self.inventory.item('potion')._with_component(POTION_CONTENTS,raw)
        await self.equip(item=item)
        self.assertFalse(await self.food.begin(self.player))
        self.assertFalse(self.food.queue.slots)
        self.assertEqual(self.inv.held,item)

    async def test_item_is_consumed_only_after_the_native_duration(self):
        await self.equip();event=await self.begin();self.assertTrue(event.cancelled)
        await self.step(1.599);self.assertEqual(self.inv.held.count,2);self.assertEqual(self.vitals.get(self.player).food,14)
        await self.step(.002)
        self.assertEqual(self.inv.held.count,1);self.assertEqual(self.vitals.get(self.player).food,18)
        self.assertAlmostEqual(self.vitals.get(self.player).saturation,2.4,places=6)
        self.assertFalse(self.food._uses);self.assertFalse(self.food.queue.slots)
    async def test_repeated_use_packets_do_not_extend_the_current_deadline(self):
        await self.equip();await self.begin();deadline=self.food._uses[self.player].deadline
        self.clock.advance(.7);await self.begin();self.assertEqual(self.food._uses[self.player].deadline,deadline)
        await self.step(.902);self.assertEqual(self.inv.held.count,1)
    async def test_release_before_finish_and_source_change_cancel_without_spending(self):
        await self.equip();await self.begin();await self.send(PlayerDigging(5,(0,0,0),0,2))
        await self.step(2.);self.assertEqual(self.inv.held.count,2);self.assertFalse(self.food._uses)
        await self.begin();await self.equip('bread',3);await self.step(2.)
        self.assertEqual(self.inv.held,self.inventory.item('bread',3));self.assertEqual(self.vitals.get(self.player).food,14)
    async def test_same_item_count_growth_does_not_cancel_and_uses_the_new_count(self):
        await self.equip();await self.begin();await self.equip('apple',6)
        self.assertIn(self.player,self.food._uses);await self.step();self.assertEqual(self.inv.held.count,5)
    async def test_offhand_flags_and_finish_status_precede_authoritative_slot(self):
        await self.equip(hand=1);packets=[];original=Connection.send
        async def send(connection,packet):packets.append(packet);await original(connection,packet)
        with patch.object(Connection,'send',send):await self.begin(1);await self.step()
        flags=[value for p in packets if isinstance(p,EntityMetadata) for key,kind,value in p.entries if key==8]
        self.assertEqual(flags,[3,0]);self.assertEqual(self.inv.slots[45].count,1)
        status=next(i for i,p in enumerate(packets) if isinstance(p,EntityStatus) and p.status==9)
        refresh=next(i for i,p in enumerate(packets) if isinstance(p,SetPlayerInventorySlot) and p.slot==40)
        self.assertLess(status,refresh)
    async def test_offhand_use_survives_hotbar_selection_but_main_use_does_not(self):
        await self.equip(hand=1);await self.begin(1);await self.send(SelectHotbar(1));await self.step()
        self.assertEqual(self.inv.slots[45].count,1)
        await self.equip();await self.vitals.set_food(self.player,10,0.);await self.begin()
        await self.send(SelectHotbar(2));await self.step();self.assertEqual(self.inv.slots[37].count,2)
    async def test_full_food_rejects_normal_food_but_always_edible_food_works(self):
        await self.vitals.set_food(self.player,20,0.);await self.equip();await self.begin()
        self.assertFalse(self.food._uses);self.assertEqual(self.inv.held.count,2)
        await self.equip('honey_bottle',1);await self.begin();await self.step(2.001)
        self.assertEqual(self.inv.held,self.inventory.item('glass_bottle'));self.assertEqual(self.vitals.get(self.player).food,20)
    async def test_food_filled_during_use_does_not_cancel_an_already_accepted_meal(self):
        await self.equip();await self.begin();await self.vitals.set_food(self.player,20,0.)
        await self.step();self.assertEqual(self.inv.held.count,1)
    async def test_fast_food_and_drink_use_their_target_durations(self):
        await self.equip('dried_kelp',2);await self.begin();await self.step(.801);self.assertEqual(self.inv.held.count,1)
        await self.equip('honey_bottle',2);await self.begin();await self.step(1.601);self.assertEqual(self.inv.held.count,2)
        await self.step(.4);self.assertEqual(self.inv.held.count,1)
        self.assertTrue(any(item and item.item_id==self.inventory.data.item_id('glass_bottle') for item in self.inv.slots))
    async def test_creative_preserves_stack_and_does_not_create_remainder(self):
        self.player.game_mode=1;await self.equip('mushroom_stew',1);await self.begin();await self.step()
        self.assertEqual(self.inv.held,self.inventory.item('mushroom_stew'));self.assertFalse(any(
            item and item.item_id==self.inventory.data.item_id('bowl') for item in self.inv.slots))
    async def test_start_and_consume_cancellation_preserve_items_and_nutrition(self):
        await self.equip();remove=self.server.events.on(ItemUseStartEvent,lambda e:setattr(e,'cancelled',True))
        await self.begin();remove();self.assertFalse(self.food._uses);self.assertFalse(self.food.queue.slots)
        remove=self.server.events.on(ItemConsumeEvent,lambda e:setattr(e,'cancelled',True))
        await self.begin();await self.step();remove()
        self.assertEqual(self.inv.held.count,2);self.assertEqual(self.vitals.get(self.player).food,14)
    async def test_release_while_start_hook_waits_cannot_start_a_stale_use(self):
        await self.equip();entered=asyncio.Event();release=asyncio.Event()
        async def wait(event):entered.set();await release.wait()
        remove=self.server.events.on(ItemUseStartEvent,wait);task=asyncio.create_task(self.begin())
        await entered.wait();await self.send(PlayerDigging(5,(0,0,0),0,5));release.set();await task;remove()
        self.assertFalse(self.food._uses);self.assertFalse(self.food.queue.slots);self.assertEqual(self.inv.held.count,2)
    async def test_stale_consume_hook_cannot_overwrite_a_newer_inventory(self):
        await self.equip();await self.begin()
        async def change(event):await self.equip('apple',6)
        remove=self.server.events.on(ItemConsumeEvent,change);await self.step();remove()
        self.assertEqual(self.inv.held.count,6);self.assertEqual(self.vitals.get(self.player).food,14)
    async def test_full_inventory_without_drop_service_does_not_destroy_remainder(self):
        self.inv.slots[9:45]=[self.inventory.item('stone',64)]*36
        await self.equip('honey_bottle',2);await self.begin();await self.step(2.001)
        self.assertEqual(self.inv.held.count,2);self.assertEqual(self.vitals.get(self.player).food,14)
    async def test_remainder_overflow_is_reserved_and_committed_with_the_meal(self):
        items=ItemEntitiesModule(self.inventory,physics=False,auto_tick=False);self.server.install(items)
        self.inv.slots[9:45]=[self.inventory.item('stone',64)]*36
        await self.equip('honey_bottle',2);await self.begin();await self.step(2.001)
        self.assertEqual(self.inv.held.count,1);self.assertEqual(self.vitals.get(self.player).food,20)
        self.assertEqual([item.stack for item in items.items],[self.inventory.item('glass_bottle')])
        self.assertEqual(items.reserved_count,0)
    async def test_cancelled_remainder_drop_preserves_the_whole_transaction(self):
        items=ItemEntitiesModule(self.inventory,physics=False,auto_tick=False);self.server.install(items)
        self.inv.slots[9:45]=[self.inventory.item('stone',64)]*36
        await self.equip('honey_bottle',2)
        self.server.events.on(ItemDropEvent,lambda e:setattr(e,'cancelled',True));await self.begin();await self.step(2.001)
        self.assertEqual(self.inv.held.count,2);self.assertEqual(self.vitals.get(self.player).food,14);self.assertFalse(items.items)
    async def test_golden_apple_adds_effects_and_milk_clears_them_with_remainders(self):
        await self.vitals.damage(self.player,5.);await self.equip('golden_apple',1);await self.begin();await self.step()
        self.assertEqual(self.effects.level(self.player,'regeneration'),2);self.assertEqual(self.effects.level(self.player,'absorption'),1)
        self.assertEqual(self.vitals.get(self.player).absorption,4.)
        await self.equip('milk_bucket',1);await self.begin();await self.step()
        self.assertFalse(self.effects._players);self.assertEqual(self.vitals.get(self.player).absorption,0.)
        self.assertEqual(self.inv.held,self.inventory.item('bucket'))
    async def test_ominous_bottle_uses_native_listener_duration_amplifier_and_flags(self):
        await self.equip(item=self.inventory.item('ominous_bottle').with_ominous_amplifier(3))
        await self.begin();await self.step()
        effect=self.effects.get(self.player,'bad_omen');self.assertIsNotNone(effect)
        self.assertEqual((effect.amplifier,effect.flags),(3,4))
        self.assertAlmostEqual(effect.expires-self.clock(),6000.)
        self.assertIsNone(self.inv.held)
    async def test_chorus_search_can_descend_more_than_32_blocks(self):
        self.player._handler.y=150.
        with patch.object(self.food.rng,'random',return_value=.5):
            self.assertTrue(await self.food._teleport(self.player,16.))
        self.assertEqual(self.player.position,(.5,64.,.5))
    async def test_chorus_rejects_liquid_inside_the_destination_body(self):
        self.world.set_block(0,64,0,86,fluid=True)
        with patch.object(self.food.rng,'random',return_value=.5):
            self.assertFalse(await self.food._teleport(self.player,16.))
        self.assertEqual(self.player.position,(.5,64.,.5))
    async def test_chorus_search_stops_when_provider_is_removed_at_a_yield(self):
        self.player._handler.y=150.
        with patch.object(self.food.rng,'random',return_value=.5):
            task=asyncio.create_task(self.food._teleport(self.player,16.));await asyncio.sleep(0)
            await self.handle.aclose();self.assertFalse(await task)
        self.assertEqual(self.player.position,(.5,150.,.5))
    async def test_suspicious_stew_preserves_crafted_effect_and_bowl(self):
        await self.equip(item=self.inventory.item('suspicious_stew').with_stew_effects(((15,100),)))
        await self.begin();await self.step()
        self.assertEqual(self.effects.level(self.player,'night_vision'),1)
        self.assertEqual(self.inv.held,self.inventory.item('bowl'))
    async def test_chorus_failure_still_consumes_and_enforces_native_cooldown(self):
        await self.equip('chorus_fruit',2)
        with patch.object(FoodModule,'_teleport',return_value=False):await self.begin();await self.step()
        self.assertEqual(self.inv.held.count,1)
        await self.begin();self.assertNotIn(self.player,self.food._uses)
        await self.step(1.001);await self.begin();self.assertIn(self.player,self.food._uses)
    async def test_consume_hook_clear_cannot_be_overwritten_by_old_effect_publication(self):
        packets=[];original=Connection.send
        async def send(connection,packet):packets.append(packet);await original(connection,packet)
        self.server.events.on(PlayerConsumedEvent,lambda event:self.effects.remove(event.player))
        await self.equip('golden_apple',1)
        with patch.object(Connection,'send',send):await self.begin();await self.step()
        from mcserver.protocol.packets.effects import EntityEffect
        self.assertFalse(self.effects._players);self.assertFalse(any(isinstance(packet,EntityEffect) for packet in packets))
        self.assertEqual(self.vitals.get(self.player).absorption,0.)
    async def test_rotten_flesh_probability_and_honey_poison_removal(self):
        await self.equip('rotten_flesh',1);await self.begin();await self.step()
        self.assertEqual(self.effects.level(self.player,'hunger'),1)
        await self.effects.apply(self.player,'poison',0,200)
        await self.equip('honey_bottle',1);await self.begin();await self.step(2.001)
        self.assertIsNone(self.effects.get(self.player,'poison'));self.assertEqual(self.effects.level(self.player,'hunger'),1)
    async def test_workbench_open_and_death_stop_pending_consumption(self):
        crafting=CraftingModule(self.inventory);self.server.install(crafting)
        await self.equip();await self.begin();await crafting.open(self.player);await self.step()
        self.assertEqual(self.inv.held.count,2);self.assertFalse(self.food._uses)
        await crafting.close_player(self.player);await self.begin();await self.vitals.damage(self.player,100.);await self.step()
        self.assertEqual(self.inv.held.count,2);self.assertFalse(self.food._uses)
    async def test_cancelled_postcommit_send_keeps_nutrition_and_can_resync(self):
        await self.equip();await self.begin();original=Connection.send
        async def cancel(connection,packet):
            if isinstance(packet,EntityStatus) and packet.status==9:raise asyncio.CancelledError()
            await original(connection,packet)
        with patch.object(Connection,'send',cancel):await self.step()
        self.assertEqual(self.inv.held.count,1);self.assertEqual(self.vitals.get(self.player).food,18)
        self.assertIn(self.player,self.food._dirty);await self.step(.051)
        self.assertFalse(self.food._dirty);self.assertFalse(self.food.queue.slots)
        self.assertEqual(self.inv.held.count,1);self.assertEqual(self.vitals.get(self.player).food,18)
    async def test_provider_removal_inside_consume_hook_cannot_commit(self):
        await self.equip();await self.begin();self.server.events.on(ItemConsumeEvent,lambda e:self.handle.aclose())
        await self.step();self.assertEqual(self.inv.held.count,2);self.assertEqual(self.vitals.get(self.player).food,14)
        self.assertFalse(self.food._uses);self.assertFalse(self.food.queue.slots)
