import asyncio,json,math
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import AnimalGrazeEvent,AnimalProductEvent,BlocksChangedEvent,EntityBabyChangedEvent,PlayerViewEvent
from mcserver.modules.sheep_grazing import SheepGrazingModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.gameplay import read_position
from mcserver.world.sheep import sheep_data,waiting_checks
import test_animal_products as fixtures

class Chance:
    def __init__(self,value=0.):self.value=value
    def random(self):return self.value

class SheepDataTests(unittest.TestCase):
    def test_native_goal_trace_has_expected_timing_and_baby_reward(self):
        native=json.loads((Path(__file__).parent/'data/sheep_native.json').read_bytes());data=sheep_data()
        self.assertEqual(len(native['traces']),16);self.assertEqual(len(native['dyes']),128)
        for baby,mode,grief,start,ate,zero,writes,shorn,age,bound in native['traces']:
            self.assertEqual(bound,data['baby_bound'] if baby else data['adult_bound'])
            if mode:
                self.assertEqual(ate/20,data['consume_seconds']);self.assertEqual(writes,int(grief))
                self.assertFalse(shorn)
                self.assertEqual(age,-24000+data['growth_seconds']*20 if baby else 0)
            else:self.assertEqual((start,ate,zero,writes),(-1,-1,-1,0))

    def test_geometric_wait_uses_bernoulli_cdf_boundaries_without_polling(self):
        for bound in (25,500):
            for checks in (0,1,5,50,100):
                lower=-math.expm1(checks*math.log1p(-1/bound))
                upper=-math.expm1((checks+1)*math.log1p(-1/bound))
                self.assertEqual(waiting_checks(bound,(lower+upper)/2),checks)
        self.assertEqual(waiting_checks(1,.999),0)
        with self.assertRaises(ValueError):waiting_checks(500,1.)

class SheepTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.ProductTCPTests.asyncSetUp(self)
        self.graze=SheepGrazingModule(self.products,self.age,auto_tick=False,rng=Chance())
        self.graze_handle=self.server.install(self.graze)
    asyncTearDown=fixtures.ProductTCPTests.asyncTearDown
    client=fixtures.ProductTCPTests.client
    player=fixtures.ProductTCPTests.player
    click=fixtures.ProductTCPTests.click
    animal=fixtures.ProductTCPTests.animal
    equip_item=fixtures.ProductTCPTests.equip_item
    flags=fixtures.ProductTCPTests.flags

    async def food(self,sheep,state=None):
        x,y,z=map(math.floor,sheep.position)
        self.world.set_block(x,y-1,z,self.graze.data['grass_default'] if state is None else state)
        return x,y-1,z
    async def begin(self,sheep):
        self.graze.track(sheep);await self.graze.tick()
    async def eat(self):
        self.clock.advance(self.graze.data['consume_seconds']+1e-6);await self.graze.tick()

    async def test_native_128_dye_cases_match_wire_inventory_and_observer_sound(self):
        native=json.loads((Path(__file__).parent/'data/sheep_native.json').read_bytes())
        normal=await self.client();creative=await self.client('CreativeColors');sheep=await self.animal('sheep')
        for color,shorn,baby,infinite,accepted,count,after,sounds,excluded in native['dyes']:
            await self.entities.set_baby(sheep,baby)
            await self.products.set_color(sheep,'white');await self.products.set_sheared(sheep,shorn)
            c=creative if infinite else normal;other=normal if infinite else creative
            p,inv=await self.equip_item(c,self.products.data['colors'][color]['name']+'_dye',2)
            await normal.barrier();await creative.barrier();source=len(c.packets);target=len(other.packets)
            await self.click(c,sheep.entity_id);await other.barrier()
            self.assertEqual(inv.held.count,count,(color,shorn,baby,infinite))
            self.assertEqual(self.products.wool_state(sheep),after|(16 if shorn else 0))
            own=[b for n,b in c.packets[source:] if n=='sound_effect' and b'item.dye.use' in b]
            peer=[b for n,b in other.packets[target:] if n=='sound_effect' and b'item.dye.use' in b]
            self.assertFalse(own);self.assertEqual(len(peer),sounds)

    async def test_dye_offhand_veto_and_changed_state_capacity_preserve_materials(self):
        c=await self.client();p,inv=await self.equip_item(c,'red_dye',2,hand=1);sheep=await self.animal('sheep')
        off=self.server.events.on(AnimalProductEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,sheep.entity_id,hand=1);off()
        self.assertEqual(inv.slots[45].count,2);self.assertEqual(self.products.color(sheep),'white')
        await self.click(c,sheep.entity_id,hand=1)
        self.assertEqual(inv.slots[45].count,1);self.assertEqual(self.products.color(sheep),'red')
        self.products.max_changed=1;second=await self.animal('sheep')
        await self.click(c,second.entity_id,hand=1)
        self.assertEqual(inv.slots[45].count,1);self.assertEqual(self.products.color(second),'white')

    async def test_milking_sound_is_relayed_to_observer_without_owner_echo(self):
        c=await self.client();other=await self.client('MilkObserver');cow=await self.animal('cow')
        await self.equip_item(c,'bucket');await c.barrier();await other.barrier()
        a=len(c.packets);b=len(other.packets)
        await self.click(c,cow.entity_id);await other.barrier()
        self.assertFalse(any(n=='sound_effect' and b'entity.cow.milk' in body for n,body in c.packets[a:]))
        self.assertTrue(any(n=='sound_effect' and b'entity.cow.milk' in body for n,body in other.packets[b:]))

    async def test_full_dye_shear_graze_shear_loop_and_wire_block_effect(self):
        c=await self.client();sheep=await self.animal('sheep')
        await self.equip_item(c,'red_dye');await self.click(c,sheep.entity_id)
        p,inv=await self.equip_item(c,'shears');await self.click(c,sheep.entity_id)
        pos=await self.food(sheep);await c.barrier();start=len(c.packets)
        await self.begin(sheep);await c.barrier()
        status=[]
        for name,body in c.packets[start:]:
            if name=='entity_status':
                r=PacketReader(body);status.append((r.read_int(),r.read_byte()))
        self.assertIn((sheep.entity_id,10),status)
        self.clock.advance(1.69);await self.graze.tick()
        self.assertTrue(self.products.is_sheared(sheep))
        self.clock.advance(.02);await self.graze.tick();await c.barrier()
        self.assertFalse(self.products.is_sheared(sheep));self.assertEqual(self.products.color(sheep),'red')
        self.assertEqual(self.world.get_block(*pos),self.graze.data['dirt'])
        effects=[];blocks=[]
        for name,body in c.packets[start:]:
            if name=='world_event':
                r=PacketReader(body);effects.append((r.read_int(),read_position(r),r.read_int(),r.read_bool()))
            elif name=='block_change':
                r=PacketReader(body);blocks.append((read_position(r),r.read_varint()))
        self.assertIn((2001,pos,self.graze.data['grass_default'],False),effects)
        self.assertIn((pos,self.graze.data['dirt']),blocks)
        await self.click(c,sheep.entity_id)
        self.assertEqual(inv.held.damage,2)
        self.assertEqual([i.stack for i in self.items.items],[self.inventory.item('red_wool')]*2)

    async def test_all_edible_tag_states_remove_plant_without_seeds(self):
        c=await self.client();sheep=await self.animal('sheep');ground=await self.food(sheep)
        for state in self.graze.data['edible']:
            self.world.set_block(2,64,0,state);await self.products.set_sheared(sheep,True)
            await self.begin(sheep);await self.eat()
            self.assertEqual(self.world.get_block(2,64,0),0)
            self.assertEqual(self.world.get_block(*ground),self.graze.data['grass_default'])
            self.assertFalse(self.products.is_sheared(sheep));self.assertFalse(self.items.items)
            self.graze.forget(sheep)

    async def test_snowy_grass_effect_uses_native_default_state(self):
        c=await self.client();sheep=await self.animal('sheep')
        snowy=next(state for state in self.graze.data['grass'] if state!=self.graze.data['grass_default'])
        pos=await self.food(sheep,snowy);await self.products.set_sheared(sheep,True)
        await self.begin(sheep);await self.eat();await c.barrier()
        values=[]
        for name,body in c.packets:
            if name=='world_event':
                r=PacketReader(body);event=r.read_int();point=read_position(r);values.append((event,point,r.read_int()))
        self.assertIn((2001,pos,self.graze.data['grass_default']),values)

    async def test_mob_griefing_false_regrows_and_baby_gains_unforced_sixty_seconds(self):
        c=await self.client();sheep=await self.animal('sheep',baby=True);pos=await self.food(sheep)
        self.age.track(sheep);self.age.accelerate(sheep,120)
        await self.products.set_sheared(sheep,True);self.graze.mob_griefing=False
        await self.begin(sheep);self.clock.advance(1.700001);before=self.age.remaining_ticks(sheep)
        await self.graze.tick()
        self.assertEqual(before-self.age.remaining_ticks(sheep),1200)
        self.assertEqual(self.age._ages[sheep].forced,120.)
        self.assertFalse(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),self.graze.data['grass_default'])

    async def test_graze_veto_and_block_only_veto_have_distinct_results(self):
        c=await self.client();sheep=await self.animal('sheep');pos=await self.food(sheep)
        await self.products.set_sheared(sheep,True)
        off=self.server.events.on(AnimalGrazeEvent,lambda e:setattr(e,'cancelled',True))
        await self.begin(sheep);await self.eat();off()
        self.assertTrue(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),self.graze.data['grass_default'])
        self.graze.forget(sheep)
        self.server.events.on(AnimalGrazeEvent,lambda e:setattr(e,'change_block',False))
        await self.begin(sheep);await self.eat()
        self.assertFalse(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),self.graze.data['grass_default'])

    async def test_changed_food_during_hook_does_not_regrow(self):
        c=await self.client();sheep=await self.animal('sheep');pos=await self.food(sheep)
        await self.products.set_sheared(sheep,True)
        self.server.events.on(AnimalGrazeEvent,lambda e:self.world.set_block(*pos,1))
        await self.begin(sheep);await self.eat()
        self.assertTrue(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),1)

    async def test_food_is_rechecked_at_current_position_on_consume_frame(self):
        c=await self.client();sheep=await self.animal('sheep');first=await self.food(sheep)
        await self.products.set_sheared(sheep,True);await self.begin(sheep)
        await self.entities.move(sheep,(5.5,64.,.5));second=await self.food(sheep)
        await self.eat()
        self.assertEqual(self.world.get_block(*first),self.graze.data['grass_default'])
        self.assertEqual(self.world.get_block(*second),self.graze.data['dirt'])

    async def test_cell_crossing_pauses_wait_and_same_cell_keeps_index_set(self):
        c=await self.client();sheep=await self.animal('sheep');self.graze.rng=Chance(.5)
        self.graze.track(sheep);record=self.graze._records[sheep];due=record.due
        cell=self.entities._cells[self.entities._cell(sheep)]
        await self.entities.move(sheep,(5.5,64.,.5))
        self.assertIs(self.entities._cells[self.entities._cell(sheep)],cell);self.assertEqual(record.due,due)
        await self.entities.move(sheep,(80.5,64.,.5))
        self.assertIsNotNone(record.paused);self.assertNotIn(sheep,self.graze.queue.pending)
        self.clock.advance(100)
        await self.entities.move(sheep,(2.5,64.,.5))
        self.assertIsNone(record.paused);self.assertAlmostEqual(record.due,due+100)

    async def test_physics_cell_crossing_pauses_grazing(self):
        c=await self.client();p=self.player(c);p._handler._confirmed_radius=0
        sheep=await self.animal('sheep');await self.entities.move(sheep,(15.8,64.,.5))
        self.graze.rng=Chance(.5);self.graze.track(sheep)
        motion=LivingPhysicsModule(self.entities,auto_tick=False);self.server.install(motion);motion.track(sheep)
        motion.velocity(sheep,(.5,0.,0.));await motion.step()
        self.assertGreaterEqual(sheep.position[0],16.)
        self.assertIsNotNone(self.graze._records[sheep].paused)

    async def test_view_unload_pauses_active_meal_until_loaded_again(self):
        c=await self.client();p=self.player(c);sheep=await self.animal('sheep');pos=await self.food(sheep)
        await self.products.set_sheared(sheep,True);await self.begin(sheep)
        self.clock.advance(.5);p._handler._confirmed_radius=-1;await self.server.events.emit(PlayerViewEvent(p))
        self.clock.advance(10);await self.graze.tick()
        self.assertTrue(self.products.is_sheared(sheep))
        p._handler._confirmed_radius=2;await self.server.events.emit(PlayerViewEvent(p))
        self.clock.advance(1.200001);await self.graze.tick()
        self.assertFalse(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),self.graze.data['dirt'])

    async def test_growth_event_resamples_chance_and_resets_old_adult_cooldown(self):
        c=await self.client();sheep=await self.animal('sheep');self.graze.rng=Chance(.5);self.graze.track(sheep)
        adult=self.graze._records[sheep].due;self.age.cooldown(sheep,300.)
        await self.entities.set_baby(sheep,True)
        self.assertLess(self.graze._records[sheep].due,adult)
        self.assertEqual(self.age.remaining_ticks(sheep),24000);self.assertFalse(self.age._ages[sheep].cooldown)
        await self.entities.set_baby(sheep,False)
        self.assertAlmostEqual(self.graze._records[sheep].due,adult)

    async def test_paused_baby_transition_does_not_count_unloaded_time_twice(self):
        sheep=await self.animal('sheep');self.graze.rng=Chance(.5);self.graze.track(sheep)
        self.clock.advance(100);await self.entities.set_baby(sheep,True)
        self.clock.advance(100);c=await self.client()
        record=self.graze._records[sheep]
        expected=waiting_checks(self.graze.data['baby_bound'],.5)*self.graze.data['ai_step']
        self.assertAlmostEqual(record.due-self.clock(),expected)

    async def test_baby_notification_cancel_still_publishes_committed_state(self):
        c=await self.client();sheep=await self.animal('sheep',baby=True);self.age.track(sheep)
        async def fail(event):raise asyncio.CancelledError()
        self.server.events.on(EntityBabyChangedEvent,fail)
        with self.assertRaises(asyncio.CancelledError):await self.entities.set_baby(sheep,False)
        await c.barrier()
        self.assertFalse(sheep.baby);self.assertNotIn(sheep,self.age._ages)
        self.assertFalse(fixtures.fixtures.baby_flags(c,sheep.entity_id)[-1])

    async def test_baby_reentry_in_maturity_notification_keeps_new_growth_record(self):
        c=await self.client();sheep=await self.animal('sheep',baby=True);await self.food(sheep)
        self.graze.rng=Chance(.5);self.graze.track(sheep)
        async def revert(event):
            if not event.baby:await self.entities.set_baby(event.entity,True)
        self.server.events.on(EntityBabyChangedEvent,revert)
        self.clock.advance(1200);await self.age.tick()
        self.assertTrue(sheep.baby);self.assertEqual(self.age.remaining_ticks(sheep),24000)
        self.assertFalse(self.age._ages[sheep].cooldown)

    async def test_maturity_notification_cancel_preserves_forced_cooldown_for_retry(self):
        c=await self.client();sheep=await self.animal('sheep',baby=True);self.age.track(sheep)
        self.age.accelerate(sheep,1200)
        async def fail(event):raise asyncio.CancelledError()
        remove=self.server.events.on(EntityBabyChangedEvent,fail)
        await self.age.tick();remove()
        self.assertFalse(sheep.baby);self.assertIn(sheep,self.age._ages)
        self.assertIn(sheep,self.age.queue.pending)
        self.clock.advance(.1);await self.age.tick();await c.barrier()
        self.assertTrue(self.age._ages[sheep].cooldown)
        self.assertEqual(self.age.remaining_ticks(sheep),23998)
        self.assertFalse(fixtures.fixtures.baby_flags(c,sheep.entity_id)[-1])

    async def test_forget_in_maturity_notification_does_not_restore_old_cooldown(self):
        c=await self.client();sheep=await self.animal('sheep',baby=True);self.age.track(sheep)
        self.age.accelerate(sheep,1200)
        self.server.events.on(EntityBabyChangedEvent,lambda event:self.age.forget(event.entity))
        await self.age.tick();await c.barrier()
        self.assertFalse(sheep.baby);self.assertNotIn(sheep,self.age._ages)
        self.assertNotIn(sheep,self.age.queue.slots)

    async def test_capacity_failure_retains_meal_for_explicit_resume(self):
        c=await self.client();sheep=await self.animal('sheep');pos=await self.food(sheep)
        await self.products.set_sheared(sheep,True);await self.begin(sheep)
        with patch.object(type(self.world),'set_blocks',side_effect=MemoryError('test budget')):await self.eat()
        self.assertTrue(self.products.is_sheared(sheep));self.assertIn('MemoryError',self.graze.queue.error)
        self.graze.resume();self.clock.advance(.051);await self.graze.tick()
        self.assertFalse(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),self.graze.data['dirt'])

    async def test_late_publish_cancel_retries_without_duplicate_growth_or_notice(self):
        c=await self.client();sheep=await self.animal('sheep',baby=True);await self.food(sheep)
        await self.products.set_sheared(sheep,True);await self.begin(sheep);notices=[]
        self.server.events.on(BlocksChangedEvent,lambda e:notices.append(e))
        async def fail(*a,**kw):raise asyncio.CancelledError()
        with patch('mcserver.modules.sheep_grazing.broadcast_changes',fail):await self.eat()
        record=self.graze._records[sheep];self.assertIsNotNone(record.dirty)
        remaining=self.age.remaining_ticks(sheep)
        self.clock.advance(.051);await self.graze.tick()
        self.assertIsNone(record.dirty);self.assertEqual(len(notices),1)
        self.assertLessEqual(remaining-self.age.remaining_ticks(sheep),2)
        self.assertEqual(self.age._ages[sheep].forced,0.)

    async def test_uninstall_in_graze_hook_prevents_world_or_actor_commit(self):
        c=await self.client();sheep=await self.animal('sheep');pos=await self.food(sheep)
        await self.products.set_sheared(sheep,True)
        self.server.events.on(AnimalGrazeEvent,lambda e:self.graze_handle.aclose())
        await self.begin(sheep);await self.eat()
        self.assertTrue(self.products.is_sheared(sheep));self.assertEqual(self.world.get_block(*pos),self.graze.data['grass_default'])
        self.assertFalse(self.graze._records or self.graze.queue.slots)

    async def test_empty_or_unloaded_policy_has_no_worker_and_parent_removal_closes_it(self):
        await self.graze_handle.aclose()
        self.graze=SheepGrazingModule(self.products,self.age,auto_tick=True);self.server.install(self.graze)
        before=set(asyncio.all_tasks());sheep=await self.animal('sheep');self.graze.track(sheep)
        self.assertEqual(before,set(asyncio.all_tasks()));self.assertIsNone(self.graze.queue.worker)
        await self.handle.aclose()
        self.assertFalse(self.graze._active or self.graze._records or self.graze.queue.slots)
        self.assertFalse(hasattr(self.entities,'_cell_observers'))
