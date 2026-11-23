import asyncio,json
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import AnimalFeedEvent,AnimalBreedEvent,ExperienceAwardEvent
from mcserver.modules.farm_animals import FarmAnimalsModule,farm_data
from mcserver.modules.entity_age import feeding_seconds
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.protocol.buffer import PacketReader
import test_entity_interaction as fixtures

class Rolls:
    def randrange(self,n):return min(5,n-1)

class FarmDataTests(unittest.TestCase):
    def test_actual_jvm_feeding_float_math(self):
        native=json.loads((Path(__file__).parent/'data/farm_native.json').read_bytes())
        for ticks,seconds in native['feeding']:self.assertEqual(feeding_seconds(ticks),seconds)
    def test_food_and_default_health_match_native_registry(self):
        from mcserver.game_data import game_data
        data=farm_data();ids=game_data()
        native=json.loads((Path(__file__).parent/'data/farm_native.json').read_bytes())
        self.assertEqual(native['jar_sha256'],data['jar_sha256'])
        self.assertEqual(set(native['attributes']),set(data['species']))
        for name,expected in native['attributes'].items():
            self.assertEqual([data['species'][name][key] for key in ('speed','health','step','jump')],expected)
        self.assertEqual(data['species']['pig']['food'],frozenset(ids.item_id(n) for n in ('carrot','potato','beetroot')))
        self.assertEqual(data['species']['chicken']['health'],4.)
        self.assertEqual(data['species']['sheep']['health'],8.)
        self.assertEqual((data['love_ticks'],data['breed_ticks'],data['cooldown_ticks']),(600,60,6000))

class FarmTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.InteractTCPTests.asyncSetUp(self)
        self.motion=LivingPhysicsModule(self.entities,auto_tick=False)
        self.server.install(self.motion)
        self.xp=ExperienceModule(self.vitals,clock=self.clock,physics=False,auto_tick=False)
        self.server.install(self.xp)
        self.farm=FarmAnimalsModule(self.inventory,self.entities,self.age,motion=self.motion,
            experience=self.xp,auto_tick=False,rng=Rolls())
        self.farm_handle=self.server.install(self.farm)
    asyncTearDown=fixtures.InteractTCPTests.asyncTearDown
    client=fixtures.InteractTCPTests.client
    player=fixtures.InteractTCPTests.player
    click=fixtures.InteractTCPTests.click

    async def animal(self,kind='pig',position=(2.5,64.,.5),baby=False):
        animal=await self.entities.spawn(self.world,kind,position,baby=baby,max_health=self.farm.data['species'][kind]['health'])
        if baby:self.age.track(animal)
        return animal
    async def food(self,c,name='carrot',count=8,hand=0):
        p=self.player(c)
        await self.inventory.set_item(p,45 if hand else 36,self.inventory.item(name,count))
        return p
    async def advance(self,n=1,physics=False):
        for _ in range(n):
            self.clock.advance(.051)
            await self.farm.tick()
            if physics:await self.motion.step()

    async def test_adult_food_consumption_heart_packet_and_second_feed_refused(self):
        c=await self.client();p=await self.food(c)
        animal=await self.animal()
        await self.click(c,animal.entity_id)
        self.assertTrue(self.farm.is_in_love(animal))
        self.assertEqual(self.inventory.inventories[p].held.count,7)
        status=[]
        for name,body in c.packets:
            if name=='entity_status':
                r=PacketReader(body)
                status.append((r.read_int(),r.read_byte()))
        self.assertIn((animal.entity_id,18),status)
        await self.click(c,animal.entity_id)
        self.assertEqual(self.inventory.inventories[p].held.count,7)

    async def test_creative_offhand_and_wrong_food(self):
        c=await self.client('CreativeFarm')
        p=await self.food(c,'wheat',hand=1)
        animal=await self.animal()
        await self.click(c,animal.entity_id,hand=1)
        self.assertFalse(self.farm.is_in_love(animal))
        await self.food(c,'potato',hand=1)
        await self.click(c,animal.entity_id,hand=1)
        self.assertTrue(self.farm.is_in_love(animal))
        self.assertEqual(self.inventory.inventories[p].slots[45].count,8)

    async def test_baby_feeding_reduces_remaining_time_and_keeps_forced_age_cooldown(self):
        c=await self.client();p=await self.food(c)
        animal=await self.animal(baby=True)
        await self.click(c,animal.entity_id)
        self.assertEqual(self.age.remaining_ticks(animal),21600)
        self.assertEqual(self.age._ages[animal].forced,120.)
        self.clock.advance(1080)
        await self.age.tick()
        self.assertFalse(animal.baby)
        self.assertTrue(self.age._ages[animal].cooldown)
        self.assertEqual(self.age.remaining_ticks(animal),2400)
        await self.click(c,animal.entity_id)
        self.assertFalse(self.farm.is_in_love(animal))
        self.assertEqual(self.inventory.inventories[p].held.count,7)
        self.clock.advance(120)
        await self.age.tick()
        await self.click(c,animal.entity_id)
        self.assertTrue(self.farm.is_in_love(animal))

    async def test_pair_breeds_after_60_ticks_and_creates_one_exact_xp_orb(self):
        c=await self.client();p=await self.food(c)
        first=await self.animal()
        second=await self.animal(position=(4.5,64.,.5))
        await self.click(c,first.entity_id);await self.click(c,second.entity_id)
        await self.advance(59)
        self.assertEqual(len(self.entities.entities),2)
        await self.advance(2)
        children=[e for e in self.entities.entities if e.baby]
        self.assertEqual(len(children),1)
        self.assertEqual((children[0].position,children[0].max_health),(first.position,10.))
        self.assertFalse(self.farm._love)
        self.assertEqual(self.age.remaining_ticks(first),6000-1)
        self.assertEqual([orb.value for orb in self.xp.orbs],[6],self.farm.rewards.worker_error)
        self.assertEqual(self.inventory.inventories[p].held.count,6)

    async def test_cooldown_expires_and_love_without_partner_times_out(self):
        c=await self.client();p=await self.food(c)
        animal=await self.animal()
        self.age.cooldown(animal,300.)
        await self.click(c,animal.entity_id)
        self.assertEqual(self.inventory.inventories[p].held.count,8)
        self.clock.advance(300)
        await self.age.tick()
        await self.click(c,animal.entity_id)
        self.assertTrue(self.farm.is_in_love(animal))
        await self.advance(600)
        self.assertFalse(self.farm.is_in_love(animal))
        self.assertFalse(self.farm.queue.pending)

    async def test_damage_clears_love_and_other_species_do_not_pair(self):
        c=await self.client();await self.food(c)
        pig=await self.animal()
        cow=await self.animal('cow',position=(4.5,64.,.5))
        await self.click(c,pig.entity_id)
        await self.food(c,'wheat')
        await self.click(c,cow.entity_id)
        await self.advance(61)
        self.assertEqual(len(self.entities.entities),2)
        await self.entities.damage(pig,1.)
        self.assertFalse(self.farm.is_in_love(pig))
        self.assertTrue(self.farm.is_in_love(cow))

    async def test_feed_and_breed_veto_keep_canonical_state(self):
        c=await self.client();p=await self.food(c)
        first=await self.animal()
        second=await self.animal(position=(4.5,64.,.5))
        remove=self.server.events.on(AnimalFeedEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,first.entity_id)
        remove()
        self.assertEqual(self.inventory.inventories[p].held.count,8)
        await self.click(c,first.entity_id);await self.click(c,second.entity_id)
        remove=self.server.events.on(AnimalBreedEvent,lambda e:setattr(e,'cancelled',True))
        await self.advance(61)
        remove()
        self.assertEqual(len(self.entities.entities),2)
        self.assertFalse(self.age.queue.slots)
        self.assertFalse(self.xp.orbs)

    async def test_xp_pool_full_retains_reward_and_death_of_parent_does_not_drop_it(self):
        c=await self.client();await self.food(c)
        self.xp.max_items=1
        await self.xp.award(self.world,7,(10.,64.,.5))
        old,=self.xp.orbs
        first=await self.animal()
        second=await self.animal(position=(4.5,64.,.5))
        await self.click(c,first.entity_id);await self.click(c,second.entity_id)
        await self.advance(61)
        self.assertTrue(any(e.baby for e in self.entities.entities))
        self.assertEqual(self.farm.rewards.pending_count,1)
        await self.entities.remove(first)
        await self.xp.remove(old)
        await self.advance(6)
        self.assertEqual([orb.value for orb in self.xp.orbs],[6])
        self.assertFalse(self.farm.rewards.pending_count)

    async def test_child_activation_failure_keeps_parents_ready_and_does_not_leak(self):
        c=await self.client();await self.food(c)
        first=await self.animal()
        second=await self.animal(position=(4.5,64.,.5))
        await self.click(c,first.entity_id);await self.click(c,second.entity_id)
        def fail(child):raise MemoryError('physics full')
        self.farm.activate=fail
        await self.advance(60)
        self.assertEqual(len(self.entities.entities),2)
        self.assertTrue(self.farm.is_in_love(first))
        self.assertTrue(self.farm.is_in_love(second))
        self.assertFalse(self.age._ages)
        self.assertFalse(self.farm.rewards.queue.slots)
        self.assertFalse(self.farm.rewards.pending_bytes)

    async def test_uninstall_from_breed_hook_preserves_parents_and_releases_worker(self):
        c=await self.client();await self.food(c)
        first=await self.animal();second=await self.animal(position=(4.5,64.,.5))
        await self.click(c,first.entity_id);await self.click(c,second.entity_id)
        async def close(event):await self.farm_handle.aclose()
        self.server.events.on(AnimalBreedEvent,close)
        await self.advance(60)
        self.assertEqual(len(self.entities.entities),2)
        self.assertFalse(self.farm._love)
        self.assertFalse(self.farm.queue.slots)

    async def test_two_awaited_feeds_cannot_consume_twice_for_one_adult(self):
        a=await self.client();b=await self.client('Beta')
        p=await self.food(a);q=await self.food(b)
        animal=await self.animal()
        entered=asyncio.Event();release=asyncio.Event()
        async def wait(event):
            if event.player is p:entered.set();await release.wait()
        remove=self.server.events.on(AnimalFeedEvent,wait)
        inv=self.inventory.inventories[p]
        job=asyncio.create_task(self.farm.feed(p,inv,animal,inv.held,0))
        await asyncio.wait_for(entered.wait(),1)
        await self.click(b,animal.entity_id)
        release.set()
        self.assertFalse(await job)
        remove()
        self.assertEqual(self.inventory.inventories[p].held.count,8)
        self.assertEqual(self.inventory.inventories[q].held.count,7)

    async def test_existing_ground_navigation_moves_mates_together(self):
        c=await self.client()
        first=await self.animal(position=(1.5,64.,.5))
        second=await self.animal(position=(7.5,64.,.5))
        await self.food(c);await self.click(c,first.entity_id)
        p=self.player(c);p._handler.x=3.5
        await self.click(c,second.entity_id)
        for _ in range(200):
            await self.advance(physics=True)
            if any(e.baby for e in self.entities.entities):break
        self.assertTrue(any(e.baby for e in self.entities.entities))
        self.assertLess(abs(first.position[0]-second.position[0]),3.)

    async def test_delayed_growth_publication_does_not_extend_forced_cooldown(self):
        c=await self.client();await self.food(c)
        animal=await self.animal(baby=True)
        await self.click(c,animal.entity_id)
        self.clock.advance(1080)
        original=self.entities.refresh
        async def delayed(**kwargs):
            self.clock.advance(30)
            await original(**kwargs)
        with patch.object(self.entities,'refresh',delayed):await self.age.tick()
        self.assertFalse(animal.baby)
        self.assertEqual(self.age.remaining_ticks(animal),1800)

    async def test_feed_near_maturity_consumes_food_with_zero_rounded_speedup(self):
        c=await self.client();p=await self.food(c)
        animal=await self.animal(baby=True)
        record=self.age._ages[animal]
        record.remaining=.95
        await self.click(c,animal.entity_id)
        self.assertEqual(self.age.remaining_ticks(animal),19)
        self.assertEqual(record.forced,0.)
        self.assertEqual(self.inventory.inventories[p].held.count,7)

    async def test_cancelled_xp_award_still_commits_birth_and_cooldowns(self):
        c=await self.client();await self.food(c)
        first=await self.animal();second=await self.animal(position=(4.5,64.,.5))
        self.server.events.on(ExperienceAwardEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,first.entity_id);await self.click(c,second.entity_id)
        await self.advance(61)
        self.assertEqual(len([e for e in self.entities.entities if e.baby]),1)
        self.assertFalse(self.xp.orbs)
        self.assertTrue(self.age._ages[first].cooldown)
