import asyncio
import random
import unittest
from unittest.mock import patch

from mcserver import PlayerDeathEvent,PlayerDeathLootEvent,PlayerRespawnedEvent,ExperienceAwardEvent
from mcserver.modules.death import PlayerDeathModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.inventory import snapshot
from mcserver.world.death import death_data,reward,scatter
import test_player_motion as fixtures


class DeathArithmeticTests(unittest.TestCase):
    def test_reward_matches_java_arithmetic_and_native_award_skips_negative(self):
        for level,raw,effective in death_data()['java_xp_arithmetic']:
            self.assertEqual(reward(level),effective)
        self.assertEqual(reward(14),98);self.assertEqual(reward(15),100)

    def test_native_definition_and_pickup_delay_are_verified(self):
        data=death_data();self.assertEqual(data['native_vanishing_definition'],{'protection':False,'vanishing_curse':True})
        self.assertEqual(data['pickup_delay_ticks'],40);self.assertEqual(data['xp_cap'],100)

    def test_scatter_is_bounded_deterministic_and_has_native_vertical_velocity(self):
        a=random.Random(42);b=random.Random(42)
        for _ in range(100):
            value=scatter(a);self.assertEqual(value,scatter(b));self.assertLessEqual(value[0]**2+value[2]**2,.250001)
            self.assertEqual(value[1],.20000000298023224)


class DeathTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.PlayerMotionTests.asyncSetUp(self)
        self.inventory=PlayerInventoryModule(creative_starter=False);self.inventory_handle=self.server.install(self.inventory)
        self.items=ItemEntitiesModule(self.inventory,auto_tick=False,physics=False,clock=self.clock,max_items=8)
        self.items_handle=self.server.install(self.items)
        self.xp=ExperienceModule(self.vitals,auto_tick=False,physics=False,clock=self.clock,rng=random.Random(4),max_orbs=16)
        self.xp_handle=self.server.install(self.xp)
        self.death=PlayerDeathModule(self.vitals,self.items,experience=self.xp,auto_tick=False,rng=random.Random(42))
        self.death_handle=self.server.install(self.death)
    asyncTearDown=fixtures.PlayerMotionTests.asyncTearDown
    player=fixtures.PlayerMotionTests.player

    def stack(self,name,count=1,**kwargs):return self.inventory.item(name,count,**kwargs)
    async def equip(self,p,slot,name,count=1,**kwargs):await self.inventory.set_item(p,slot,self.stack(name,count,**kwargs))
    async def kill(self,p):return await self.vitals.damage(p,1000.,bypass_immunity=True)
    def points(self):return sum(o.value*o.count for o in self.xp.orbs)

    async def test_owned_inventory_xp_are_transferred_once_with_native_delay(self):
        p=await self.player();await self.equip(p,36,'stone',7);await self.equip(p,45,'diamond_sword')
        await self.vitals.set_experience(p,.25,5,66);await self.kill(p)
        self.assertTrue(self.vitals.get(p).dead);self.assertFalse(any(self.inventory.inventories[p].slots))
        self.assertEqual(sorted(e.stack.count for e in self.items.items),[1,7]);self.assertEqual(self.points(),35)
        self.assertEqual((self.vitals.get(p).progress,self.vitals.get(p).level,self.vitals.get(p).experience),(0.,0,0))
        self.assertTrue(all(e.ready_at==self.clock.now+2 for e in self.items.items))
        before=tuple(self.items.items);await self.server.events.emit(PlayerDeathEvent(p,'minecraft:generic',None,'again'))
        self.assertEqual(tuple(self.items.items),before);self.assertEqual(self.points(),35)
        self.assertEqual(self.death.pending_count,0);self.assertEqual(self.death.pending_bytes,0)

    async def test_keep_inventory_preserves_inventory_curse_and_all_xp(self):
        self.death.keep_inventory=True;p=await self.player()
        await self.equip(p,8,'diamond_boots',enchantments={'vanishing_curse':1});await self.vitals.set_experience(p,.7,8,155)
        before=snapshot(self.inventory.inventories[p]);await self.kill(p)
        self.assertEqual(snapshot(self.inventory.inventories[p]),before)
        self.assertEqual((self.vitals.get(p).progress,self.vitals.get(p).level,self.vitals.get(p).experience),(.7,8,155))
        self.assertFalse(self.items.items);self.assertFalse(self.xp.orbs)

    async def test_vanishing_is_removed_without_spawning_and_other_enchants_survive(self):
        p=await self.player();await self.equip(p,8,'diamond_boots',enchantments={'vanishing_curse':1})
        await self.equip(p,36,'diamond_sword',enchantments={'sharpness':3});await self.kill(p)
        self.assertEqual(len(self.items.items),1);self.assertEqual(self.items.items[0].stack.enchantments,self.stack('diamond_sword',enchantments={'sharpness':3}).enchantments)
        self.assertFalse(any(self.inventory.inventories[p].slots))

    async def test_cursor_grid_pending_inputs_drop_but_derived_preview_does_not(self):
        p=await self.player();inv=self.inventory.inventories[p]
        inv.slots[0]=self.stack('diamond',64);inv.slots[1]=self.stack('oak_planks',3);inv.cursor=self.stack('dirt',2);inv.bump()
        self.inventory.hold_returns(p,(self.stack('cobblestone',4),))
        await self.kill(p)
        self.assertEqual(sorted((e.stack.item_id,e.stack.count) for e in self.items.items),sorted((self.stack(n).item_id,c) for n,c in (('oak_planks',3),('dirt',2),('cobblestone',4))))
        self.assertIsNone(inv.cursor);self.assertFalse(self.inventory.pending_items(p));self.assertFalse(any(inv.slots))

    async def test_workbench_inputs_are_included_once_before_close_returns(self):
        crafting=CraftingModule(self.inventory);self.server.install(crafting);p=await self.player()
        self.assertTrue(await crafting.open(p))
        session=crafting._sessions[p];session.grid[0]=self.stack('oak_planks',3);session.result=self.stack('diamond',64);session.version+=1
        await self.kill(p)
        self.assertEqual(len(self.items.items),1);self.assertEqual(self.items.items[0].stack,self.stack('oak_planks',3))
        self.assertNotIn(p,crafting._sessions);self.assertFalse(self.inventory.pending_items(p))

    async def test_cancellable_loot_event_keeps_sources_without_undoing_death(self):
        p=await self.player();await self.equip(p,36,'stone',7);await self.vitals.set_experience(p,.3,3,50)
        self.server.events.on(PlayerDeathLootEvent,lambda event:setattr(event,'cancelled',True))
        await self.kill(p)
        self.assertTrue(self.vitals.get(p).dead);self.assertEqual(self.inventory.inventories[p].slots[36],self.stack('stone',7))
        self.assertEqual(self.vitals.get(p).level,3);self.assertFalse(self.items.items);self.assertFalse(self.xp.orbs)
        self.assertEqual(self.death.pending_bytes,0);self.assertFalse(self.death.queue.slots)

    async def test_loot_event_can_customize_stacks_and_reward(self):
        p=await self.player();await self.equip(p,36,'stone',7)
        def customize(event):event.stacks=(self.stack('dirt',2),);event.experience=5
        self.server.events.on(PlayerDeathLootEvent,customize);await self.kill(p)
        self.assertEqual(self.items.items[0].stack,self.stack('dirt',2));self.assertEqual(self.points(),5)

    async def test_global_xp_award_veto_does_not_consume_inventory_or_xp(self):
        p=await self.player();await self.equip(p,36,'stone');await self.vitals.set_experience(p,.5,5,67)
        remove = self.server.events.on(ExperienceAwardEvent,lambda event:setattr(event,'cancelled',True))
        await self.kill(p)
        remove()
        await self.server.events.emit(PlayerDeathEvent(p, 'minecraft:generic', None, 'again'))
        self.assertIsNotNone(self.inventory.inventories[p].slots[36]);self.assertEqual(self.vitals.get(p).level,5)
        self.assertFalse(self.items.items);self.assertFalse(self.xp.orbs);self.assertEqual(self.items.reserved_count,0)

    async def test_source_change_during_loot_callback_aborts_stale_plan(self):
        p=await self.player();await self.equip(p,36,'stone')
        async def change(event):await self.equip(p,36,'dirt')
        self.server.events.on(PlayerDeathLootEvent,change);await self.kill(p)
        self.assertEqual(self.inventory.inventories[p].slots[36],self.stack('dirt'));self.assertFalse(self.items.items)
        self.assertEqual(self.death.stale_plans,1);self.assertEqual(self.death.pending_bytes,0)

    async def test_rule_change_during_loot_callback_preserves_sources(self):
        p=await self.player();await self.equip(p,36,'stone')
        self.server.events.on(PlayerDeathLootEvent,lambda event:setattr(self.death,'keep_inventory',True));await self.kill(p)
        self.assertIsNotNone(self.inventory.inventories[p].slots[36]);self.assertFalse(self.items.items)

    async def test_capacity_defers_world_owned_loot_and_survives_player_disconnect(self):
        self.items.max_items=0;self.xp.max_items=0;p=await self.player()
        await self.equip(p,36,'stone',7);await self.vitals.set_experience(p,.5,5,60);await self.kill(p)
        self.assertFalse(any(self.inventory.inventories[p].slots));self.assertEqual(self.vitals.get(p).level,0)
        self.assertEqual(self.death.pending_count,1);self.assertGreater(self.death.pending_bytes,0)
        await p.connection.close();self.items.max_items=8;self.xp.max_items=16;self.clock.advance(.3)
        await self.death.tick();self.assertEqual(self.items.items[0].stack,self.stack('stone',7));self.assertEqual(self.points(),35)
        self.assertEqual(self.death.pending_count,0);self.assertEqual(self.death.pending_bytes,0)

    async def test_partial_materialization_handles_pool_smaller_than_one_inventory(self):
        self.items.max_items=1;p=await self.player()
        await self.equip(p,36,'stone');await self.equip(p,37,'dirt');await self.equip(p,38,'cobblestone');await self.kill(p)
        self.assertEqual(self.death.pending_count,1);self.assertFalse(self.items.items)
        seen=[]
        for _ in range(3):
            self.clock.advance(.3);await self.death.tick();self.assertEqual(len(self.items.items),1)
            entity=self.items.items[0];seen.append(entity.stack.item_id);await self.items.remove(entity)
        self.assertEqual(set(seen),{self.stack(n).item_id for n in ('stone','dirt','cobblestone')})
        self.assertEqual(self.death.pending_count,0)

    async def test_pending_entry_and_byte_limits_preserve_unaccepted_sources(self):
        self.items.max_items=0;self.death.max_pending_bytes=64;p=await self.player();await self.equip(p,36,'stone')
        await self.kill(p);self.assertIsNotNone(self.inventory.inventories[p].slots[36])
        self.assertEqual(self.death.capacity_fallbacks,1);self.assertEqual(self.death.pending_count,0);self.assertEqual(self.death.pending_bytes,0)

    async def test_deferred_lifetimes_expire_instead_of_resetting(self):
        self.items.max_items=0;self.xp.max_items=0;p=await self.player()
        await self.equip(p,36,'stone');await self.vitals.set_experience(p,.5,5,60);await self.kill(p)
        self.clock.advance(301);self.items.max_items=8;self.xp.max_items=16;await self.death.tick()
        self.assertFalse(self.items.items);self.assertFalse(self.xp.orbs);self.assertEqual(self.death.pending_count,0)

    async def test_cancelled_publication_keeps_committed_ownership_and_no_duplicates(self):
        p=await self.player();await self.equip(p,36,'stone');await self.vitals.set_experience(p,.5,5,60)
        async def cancel(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.inventory,'refresh_inventory',cancel):
            with self.assertRaises(asyncio.CancelledError):await self.kill(p)
        self.assertFalse(any(self.inventory.inventories[p].slots));self.assertEqual(len(self.items.items),1);self.assertEqual(self.points(),35)
        await self.death.refresh(p);await self.server.events.emit(PlayerDeathEvent(p,'minecraft:generic',None,'again'))
        self.assertEqual(len(self.items.items),1);self.assertEqual(self.points(),35)

    async def test_no_idle_worker_and_duplicate_parent_policy_is_rejected(self):
        before=set(asyncio.all_tasks());p=await self.player()
        self.assertIsNone(self.death.queue.worker);self.assertEqual(before,set(asyncio.all_tasks()))
        with self.assertRaises(ValueError):self.server.install(PlayerDeathModule(self.vitals,self.items))
        self.assertIs(self.vitals._death_loot,self.death)

    async def test_parent_close_cleans_pending_and_all_reserved_budgets(self):
        self.items.max_items=0;p=await self.player();await self.equip(p,36,'stone');await self.kill(p)
        self.assertEqual(self.death.pending_count,1);await self.items_handle.aclose()
        self.assertFalse(self.death._active);self.assertEqual(self.death.pending_bytes,0);self.assertFalse(self.death.queue.slots)

    async def test_uninstalled_policy_retains_framework_default_inventory_and_xp(self):
        await self.death_handle.aclose();p=await self.player();await self.equip(p,36,'stone');await self.vitals.set_experience(p,.5,5,60)
        await self.kill(p);self.assertIsNotNone(self.inventory.inventories[p].slots[36]);self.assertEqual(self.vitals.get(p).level,5)
        self.assertFalse(self.items.items);self.assertFalse(self.xp.orbs)

    async def test_parent_removed_from_loot_hook_aborts_without_late_source_clear(self):
        p=await self.player();await self.equip(p,36,'stone');await self.vitals.set_experience(p,.5,5,60)
        async def remove(event):await self.items_handle.aclose()
        self.server.events.on(PlayerDeathLootEvent,remove);await self.kill(p)
        self.assertIsNotNone(self.inventory.inventories[p].slots[36]);self.assertEqual(self.vitals.get(p).level,5)
        self.assertFalse(self.death._active);self.assertEqual(self.death.pending_bytes,0)

    async def test_parent_removed_from_xp_hook_aborts_without_late_source_clear(self):
        p=await self.player();await self.equip(p,36,'stone');await self.vitals.set_experience(p,.5,5,60)
        async def remove(event):await self.xp_handle.aclose()
        self.server.events.on(ExperienceAwardEvent,remove);await self.kill(p)
        self.assertIsNotNone(self.inventory.inventories[p].slots[36]);self.assertEqual(self.vitals.get(p).level,5)
        self.assertFalse(self.death._active);self.assertEqual(self.items.reserved_count,0)

    async def test_cancel_before_commit_releases_all_fallback_reservations(self):
        p=await self.player();await self.equip(p,36,'stone')
        async def cancel(event):raise asyncio.CancelledError()
        self.server.events.on(PlayerDeathLootEvent,cancel)
        with self.assertRaises(asyncio.CancelledError):await self.kill(p)
        self.assertIsNotNone(self.inventory.inventories[p].slots[36]);self.assertFalse(self.items.items)
        self.assertEqual(self.death.pending_bytes,0);self.assertFalse(self.death.queue.slots)

    async def test_pending_entry_limit_and_processed_player_limit_preserve_sources(self):
        self.items.max_items=0;self.death.queue.capacity=1
        p=await self.player();await self.equip(p,36,'stone');await self.kill(p)
        q=await self.player();await self.equip(q,36,'dirt');await self.kill(q)
        self.assertEqual(self.death.pending_count,1);self.assertIsNotNone(self.inventory.inventories[q].slots[36])
        self.death.max_players=1;r=await self.player();await self.equip(r,36,'cobblestone');await self.kill(r)
        self.assertIsNotNone(self.inventory.inventories[r].slots[36]);self.assertEqual(self.death.capacity_fallbacks,2)

    async def test_small_xp_pool_materializes_value_fragments_without_loss(self):
        self.xp.max_items=1;p=await self.player();await self.vitals.set_experience(p,.5,15,300);await self.kill(p)
        self.assertEqual(self.death.pending_count,1);total=0
        for _ in range(10):
            self.clock.advance(.3);await self.death.tick()
            for orb in self.xp.orbs:total+=orb.value*orb.count;await self.xp.remove(orb)
            if not self.death.pending_count:break
        self.assertEqual(total,100);self.assertEqual(self.death.pending_count,0)

    async def test_high_altitude_drops_use_explicit_height_extension_and_void_is_discarded(self):
        height=self.world.encoder.min_y+self.world.encoder.height+100
        p=await self.player((.5,float(height),.5));await self.equip(p,36,'stone');await self.kill(p)
        self.assertEqual(len(self.items.items),1);self.assertGreater(self.items.items[0].y,height)
        q=await self.player((.5,float(self.world.encoder.min_y-100),.5));await self.equip(q,36,'dirt')
        await self.vitals.set_experience(q,.5,5,60);await self.kill(q)
        self.assertEqual(len(self.items.items),1);self.assertEqual(self.points(),0);self.assertFalse(any(self.inventory.inventories[q].slots))

    async def test_deferred_spawn_keeps_original_pickup_and_expiry_deadlines(self):
        self.items.max_items=0;p=await self.player();await self.equip(p,36,'stone');await self.kill(p)
        self.clock.advance(10);self.items.max_items=8;await self.death.tick()
        item=self.items.items[0];self.assertEqual(item.ready_at,self.clock.now)
        self.assertEqual(item.expires_at,1300.)

    async def test_owned_source_plan_rejects_stale_grid_and_unregisters_on_close(self):
        crafting=CraftingModule(self.inventory);handle=self.server.install(crafting);p=await self.player()
        await crafting.open(p);session=crafting._sessions[p];session.grid[0]=self.stack('stone');session.version+=1
        plan=self.inventory.prepare_clear(p);session.grid[0]=self.stack('dirt');session.version+=1
        self.assertFalse(plan.valid())
        with self.assertRaises(RuntimeError):plan.commit()
        self.assertEqual(session.grid[0],self.stack('dirt'))
        await handle.aclose();self.assertFalse(self.inventory._owned_sources)

    async def test_unmanaged_game_mode_still_completes_death(self):
        self.inventory.game_modes = frozenset((0, 2))
        player = await self.player(mode=1)
        await self.vitals.set_experience(player, .5, 4, 51)
        self.assertNotIn(player, self.inventory.inventories)
        self.assertTrue(await self.kill(player))
        self.assertTrue(self.vitals.get(player).dead)
        self.assertEqual(self.vitals.get(player).experience, 51)

    async def test_keep_full_inventory_preserves_menu_overflow_until_there_is_room(self):
        self.death.keep_inventory = True
        crafting = CraftingModule(self.inventory)
        self.server.install(crafting)
        player = await self.player()
        self.assertTrue(await crafting.open(player))
        inv = self.inventory.inventories[player]
        inv.slots[9:45] = [self.stack('stone', 64)] * 36
        cursor = inv.cursor = self.stack('dirt', 2)
        grid = crafting._sessions[player].grid
        log = grid[0] = self.stack('oak_log', 3)
        await self.kill(player)
        self.assertEqual(inv.cursor, cursor)
        self.assertEqual(self.inventory.pending_items(player), (log,))
        self.assertFalse(self.items.items)
        # Re-enable actions and exercise the ordinary inventory-change path.
        self.vitals.get(player).dead = False
        self.assertFalse(await self.inventory.flush_returns(player))
        self.assertFalse(self.items.items)
        await self.inventory.set_item(player, 9, None)
        self.assertEqual(inv.slots[9], log)
        self.assertFalse(self.inventory.pending_items(player))

    async def test_live_drops_use_native_void_threshold(self):
        limit = self.world.encoder.min_y - 64.
        player = await self.player((.5, limit, .5))
        await self.equip(player, 36, 'stone')
        await self.vitals.set_experience(player, .5, 1, 8)
        await self.kill(player)
        item, = self.items.items
        orb, = self.xp.orbs
        await self.items.tick()
        await self.xp.tick()
        self.assertTrue(item.alive and orb.alive)
        item.y = orb.y = limit - .001
        await self.items.tick()
        await self.xp.tick()
        self.assertFalse(item.alive or orb.alive)

    async def test_removed_ownership_source_invalidates_prepared_death(self):
        player = await self.player()
        await self.equip(player, 36, 'stone')
        remove = self.inventory.add_owned_source(lambda player: None)
        self.server.events.on(PlayerDeathLootEvent, lambda event: remove())
        await self.kill(player)
        self.assertIsNotNone(self.inventory.inventories[player].slots[36])
        self.assertFalse(self.items.items)

    async def test_delayed_menu_return_cannot_drop_protected_items_after_respawn(self):
        from mcserver import ItemDropEvent
        self.death.keep_inventory = True
        player = await self.player()
        inv = self.inventory.inventories[player]
        inv.slots[9:45] = [self.stack('stone', 64)] * 36
        stack = self.stack('oak_log', 3)
        self.inventory.hold_returns(player, (stack,))
        entered, finish = asyncio.Event(), asyncio.Event()

        async def wait_for_respawn(event):
            entered.set()
            await finish.wait()

        self.server.events.on(ItemDropEvent, wait_for_respawn)
        flush = asyncio.create_task(self.inventory.flush_returns(player))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.kill(player)
            self.vitals.get(player).dead = False
        finally:
            finish.set()
        self.assertFalse(await flush)
        self.assertEqual(self.inventory.pending_items(player), (stack,))
        self.assertFalse(self.items.items)
