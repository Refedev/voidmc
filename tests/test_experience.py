import asyncio
import json
from pathlib import Path
import random
import struct
import unittest
from unittest.mock import patch

from mcserver import (Server,PlatformGenerator,PlayerJoinEvent,ExperiencePickupEvent,ExperienceAwardEvent,
    PlayerPositionEvent,PlayerWorldResetEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.protocol.packets.entities import EntityMetadata,SpawnEntity,CollectItem,RemoveEntities
from mcserver.protocol.packets.vitals import SetExperience
from mcserver.protocol.state import State
from mcserver.world.experience import needed,gain,gain_steps,split,cooking_experience
from test_survival import Clock,Writer

FIXTURE=Path(__file__).parent/'data/experience_reference.json'


class ExperienceArithmeticTests(unittest.TestCase):
    def test_float32_balances_match_independent_standalone_java(self):
        rows=json.loads(FIXTURE.read_bytes())['balance_cases']
        for row in rows:
            progress=struct.unpack('>f',bytes.fromhex(row['input_progress_bits']))[0]
            steps=gain_steps(progress,row['input_level'],row['input_total'],row['points']);cooperative=0
            try:
                while True:next(steps);cooperative+=1
            except StopIteration as result:balance=result.value
            self.assertEqual(struct.pack('>f',balance.progress).hex(),row['progress_bits'],row)
            self.assertEqual((balance.level,balance.total),(row['level'],row['total']),row)
            if row['points']==2147483647:self.assertGreater(cooperative,100)
    def test_native_level_cost_breaks_and_orb_split_budget(self):
        self.assertEqual([needed(v) for v in (0,14,15,29,30,31)],[7,35,37,107,112,121])
        for points in (0,1,2,3,7,17,2477,5000,10000):
            values=split(points);self.assertEqual(sum(values),points)
            self.assertTrue(all(v in (2477,1237,617,307,149,73,37,17,7,3,1) for v in values))
        with self.assertRaises(MemoryError):split(2147483647)
        with self.assertRaises(ValueError):gain(0.,0,0,2478)
    def test_native_cooking_float_rounding_and_random_fraction(self):
        self.assertEqual(cooking_experience(10,.7,lambda:0.99),7)
        self.assertEqual(cooking_experience(1,.7,lambda:0.),1)
        self.assertEqual(cooking_experience(1,.7,lambda:.999),0)
        self.assertEqual(cooking_experience(64,2.,lambda:1.),128)
        with self.assertRaises(MemoryError):cooking_experience(0x7fffffff,2.,lambda:0.)


class ExperienceStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.clock=Clock();self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.module=ExperienceModule(self.vitals,physics=False,auto_tick=False,clock=self.clock,rng=random.Random(3))
        self.handle=self.server.install(self.module);self.player=await self.make_player('XP')
    async def asyncTearDown(self):
        await self.server.shutdown();self.assertFalse(self.module._items);self.assertFalse(self.module._prepared)
        self.assertFalse(self.module._viewers);self.assertFalse(self.module._pending_xp)
    async def make_player(self,name):
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username=name;c.uuid=offline_uuid(name);c.entity_id=self.server.next_entity_id()
        h=c.play;h.instance=self.world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.world.players.add(h.player);await self.server.events.emit(PlayerJoinEvent(h.player));return h.player
    async def spawn(self,value=7,pos=(.5,64.,.5)):
        entities=await self.module.award(self.world,value,pos,velocity=(0.,0.,0.));self.assertTrue(entities);return entities[0]
    async def test_bare_server_has_no_xp_or_tick_and_installed_empty_module_is_idle(self):
        other=Server();self.assertFalse(hasattr(other,'_experience_service'))
        self.assertFalse(self.module._watchers);self.assertIsNone(self.module._worker)
        before=len(asyncio.all_tasks());await asyncio.sleep(.02);self.assertEqual(len(asyncio.all_tasks()),before)
    async def test_reservation_abort_and_late_invalid_instance_cannot_consume_capacity(self):
        batch=self.module.reserve(self.world,7,(2.,64.,2.));self.assertEqual(self.module.reserved_count,1)
        self.assertFalse(self.module.orbs);batch.abort();self.assertEqual(self.module.reserved_count,0)
        self.module.max_items=0
        with self.assertRaises(MemoryError):self.module.reserve(self.world,7,(2.,64.,2.))
        self.assertEqual(self.module.reserved_count,0)
        with self.assertRaises(ValueError):self.module.reserve(self.world,7,(float('nan'),64.,2.))
    async def test_pickup_commits_one_orb_then_native_balance_and_collection_order(self):
        orb=await self.spawn();packets=[];original=Connection.send
        async def send(connection,packet):packets.append(packet);await original(connection,packet)
        with patch.object(Connection,'send',send):self.assertTrue(await self.module.pickup(self.player,orb))
        state=self.vitals.get(self.player);self.assertEqual((state.level,state.experience,state.progress),(1,7,0.))
        self.assertFalse(orb.alive)
        self.assertLess(next(i for i,p in enumerate(packets) if isinstance(p,CollectItem)),next(i for i,p in enumerate(packets) if isinstance(p,RemoveEntities)))
        self.assertEqual([p.count for p in packets if isinstance(p,CollectItem)],[1])
        self.assertEqual([(p.level,p.total) for p in packets if isinstance(p,SetExperience)],[(1,7)])
    async def test_merged_count_is_collected_one_share_per_two_ticks(self):
        orb=await self.spawn();orb.count=3
        self.assertTrue(await self.module.pickup(self.player,orb));self.assertEqual(orb.count,2)
        self.assertFalse(await self.module.pickup(self.player,orb));self.clock.now+=.099
        self.assertFalse(await self.module.pickup(self.player,orb));self.clock.now+=.002
        self.assertTrue(await self.module.pickup(self.player,orb));self.assertEqual(orb.count,1)
        self.clock.now+=.1;await self.module.tick();self.assertFalse(orb.alive)
        self.assertEqual(self.vitals.get(self.player).experience,21)
    async def test_two_players_cannot_both_receive_the_same_share(self):
        other=await self.make_player('Other');orb=await self.spawn();entered=asyncio.Event();release=asyncio.Event()
        async def pause(event):entered.set();await release.wait()
        self.server.events.on(ExperiencePickupEvent,pause)
        first=asyncio.create_task(self.module.pickup(self.player,orb));await entered.wait()
        self.assertFalse(await self.module.pickup(other,orb));release.set();self.assertTrue(await first)
        self.assertEqual(self.vitals.get(other).experience,0)
    async def test_cancelled_or_stale_pickup_preserves_orb_and_player_xp(self):
        orb=await self.spawn()
        remove=self.server.events.on(ExperiencePickupEvent,lambda event:setattr(event,'cancelled',True))
        self.assertFalse(await self.module.pickup(self.player,orb));remove()
        async def mutate(event):await self.vitals.set_experience(event.player,.5,3,40)
        self.server.events.on(ExperiencePickupEvent,mutate)
        self.assertFalse(await self.module.pickup(self.player,orb));self.assertTrue(orb.alive)
        self.assertEqual(self.vitals.get(self.player).experience,40)
    async def test_award_cancel_and_removal_inside_prepare_leave_no_entities(self):
        remove=self.server.events.on(ExperienceAwardEvent,lambda e:setattr(e,'cancelled',True))
        self.assertEqual(await self.module.award(self.world,7,(2.,64.,2.)),());remove()
        self.server.events.on(ExperienceAwardEvent,lambda e:self.handle.aclose())
        self.assertEqual(await self.module.award(self.world,7,(2.,64.,2.)),())
        self.assertFalse(self.module.orbs)
    async def test_prepared_merge_guard_and_capacity_only_charge_new_entities(self):
        orb=await self.spawn();self.module.max_items=1
        with patch.object(self.module.rng,'randrange',return_value=orb.entity_id%40):
            batch=self.module.reserve(self.world,7,orb.position)
        self.assertEqual(batch.entities,());self.assertEqual(self.module.reserved_count,0)
        orb.serial+=1;self.assertFalse(batch.valid());batch.abort()
        with patch.object(self.module.rng,'randrange',return_value=orb.entity_id%40):
            batch=self.module.reserve(self.world,7,orb.position)
        batch.commit();self.assertEqual(orb.count,2);await batch.publish()
    async def test_different_instance_or_unacknowledged_orb_cannot_be_picked_up(self):
        orb=await self.spawn();h=self.player.connection.play
        h.instance=self.server.create_instance('other',PlatformGenerator(radius=32))
        self.assertFalse(await self.module.pickup(self.player,orb));h.instance=self.world
        h._confirmed_center=None;h._confirmed_radius=-1;h._chunk_watermark=None;h.tracker.update(40,40,2)
        self.assertFalse(await self.module.pickup(self.player,orb));self.assertTrue(orb.alive)
    async def test_large_direct_grant_cooperates_and_rejects_changed_player_state(self):
        job=asyncio.create_task(self.module.give_points(self.player,2147483647));await asyncio.sleep(0)
        await self.vitals.set_experience(self.player,.25,4,100);self.assertFalse(await job)
        self.assertEqual(self.vitals.get(self.player).experience,100)
    async def test_expiry_releases_indices_and_static_orb_sleeps_until_real_deadline(self):
        orb=await self.spawn(pos=(12.,65.,12.));self.clock.now+=1;await self.module.tick()
        self.assertFalse(self.module._moving);self.assertFalse(orb.merge_pending)
        self.assertGreater(self.module._delay(),100)
        self.clock.now+=300;await self.module.tick();self.assertFalse(self.module.orbs);self.assertFalse(self.module._cells)
    async def test_removal_from_spawn_writer_cannot_wait_for_own_replication_lock(self):
        original=Connection.send;triggered=False
        async def send(connection,packet):
            nonlocal triggered
            await original(connection,packet)
            if isinstance(packet,SpawnEntity) and not triggered:triggered=True;await self.handle.aclose()
        with patch.object(Connection,'send',send):
            await asyncio.wait_for(self.module.award(self.world,7,(.5,64.,.5)),1)
        self.assertTrue(triggered);self.assertTrue(self.player.connection.closing)

    async def test_interrupted_xp_hud_write_is_repaired_without_granting_twice(self):
        entered=asyncio.Event();original=Connection.send;packets=[]
        async def send(connection,packet):
            if isinstance(packet,SetExperience):entered.set()
            await original(connection,packet);packets.append(packet)
        await self.player.connection._send_lock.acquire()
        with patch.object(Connection,'send',send):
            job=asyncio.create_task(self.module.give_points(self.player,7))
            try:
                await asyncio.wait_for(entered.wait(),1);job.cancel();await asyncio.gather(job,return_exceptions=True)
                self.assertEqual(self.vitals.get(self.player).experience,7);self.assertIn(self.player,self.module._pending_xp)
            finally:self.player.connection._send_lock.release()
            await self.module._publish()
        self.assertEqual(self.vitals.get(self.player).experience,7);self.assertFalse(self.module._pending_xp)
        self.assertEqual([p.total for p in packets if isinstance(p,SetExperience)],[7])

    async def test_vitals_and_orb_hud_writers_cannot_restore_an_older_balance(self):
        entered=asyncio.Event();release=asyncio.Event();original=Connection.send;packets=[];first=True
        async def send(connection,packet):
            nonlocal first
            if isinstance(packet,SetExperience) and first:
                first=False;entered.set();await release.wait()
            await original(connection,packet)
            if isinstance(packet,SetExperience):packets.append((packet.progress,packet.level,packet.total))
        with patch.object(Connection,'send',send):
            a=asyncio.create_task(self.module.give_points(self.player,7));await entered.wait()
            b=asyncio.create_task(self.vitals.set_experience(self.player,.5,3,40));await asyncio.sleep(0)
            release.set();await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(packets[-1],(.5,3,40));self.assertEqual(self.vitals.get(self.player).experience,40)

    async def test_scan_merge_requires_native_id_group_and_preserves_younger_age(self):
        first=await self.spawn(pos=(12.,65.,12.))
        for _ in range(39):self.server.next_entity_id()
        self.clock.now+=1;second=await self.spawn(pos=(12.,65.,12.))
        self.assertEqual((second.entity_id-first.entity_id)%40,0)
        different=await self.spawn(pos=(12.,65.,12.));self.module._merge(first)
        self.assertEqual(first.count,2);self.assertFalse(second.alive);self.assertTrue(different.alive)
        self.assertEqual(first.expires_at,second.expires_at)

    async def test_removal_inside_xp_hud_writer_closes_without_waiting_on_own_lock(self):
        original=Connection.send;triggered=False
        async def send(connection,packet):
            nonlocal triggered
            await original(connection,packet)
            if isinstance(packet,SetExperience) and not triggered:triggered=True;await self.handle.aclose()
        with patch.object(Connection,'send',send):await asyncio.wait_for(self.module.give_points(self.player,7),1)
        self.assertTrue(triggered);self.assertTrue(self.player.connection.closing)

    async def test_retired_orb_cannot_merge_live_credit_into_a_deleted_record(self):
        first=await self.spawn(pos=(12.,65.,12.))
        for _ in range(39):self.server.next_entity_id()
        second=await self.spawn(pos=(12.,65.,12.));self.module._merge(first);self.module._merge(second)
        self.assertTrue(first.alive);self.assertEqual(first.count,2);self.assertFalse(second.alive)

    async def test_merge_maintenance_is_fair_when_each_round_has_one_record_budget(self):
        self.module.physics_budget=1
        for i in range(5):await self.module.award(self.world,7,(12.+3*i,65.,12.))
        self.clock.now+=1
        for _ in range(5):await self.module.tick()
        self.assertTrue(all(not orb.merge_pending for orb in self.module.orbs))

    async def test_moving_orb_retries_pickup_when_standing_player_has_not_moved(self):
        from mcserver.world.experience_physics import ExperiencePhysics
        self.module.physics=True;self.module._physics=ExperiencePhysics()
        orb=await self.spawn(pos=(6.,64.25,.5));orb.retry_at=float('inf')
        for _ in range(200):
            self.clock.now+=.05;await self.module.tick()
            if not orb.alive:break
        self.assertFalse(orb.alive);self.assertEqual(self.vitals.get(self.player).experience,7)


class ExperiencePhysicsTests(unittest.TestCase):
    def setUp(self):
        from mcserver.world.experience_physics import ExperiencePhysics
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32))
        self.physics=ExperiencePhysics()
    def test_native_dry_gravity_and_attraction_use_xp_not_item_forces(self):
        pos,vel,ground,rest=self.physics.move(self.world,(.5,68.,.5),(0.,0.,0.),{})
        self.assertAlmostEqual(pos[1],67.97);self.assertAlmostEqual(vel[1],-.03*0.9800000190734863)
        pos,vel,ground,rest=self.physics.move(self.world,(.5,68.,.5),(0.,0.,0.),{},(4.5,68.,.5))
        self.assertAlmostEqual(pos[0],.525);self.assertGreater(vel[0],0.)
    def test_half_block_shape_support_and_fall_can_sleep_after_settling(self):
        slab=self.physics.data.by_name['oak_slab'];state=slab.state(type='bottom',waterlogged=False)
        self.world.set_block(1,64,1,state);position=(1.5,68.,1.5);velocity=(0.,0.,0.)
        for _ in range(200):
            position,velocity,ground,rest=self.physics.move(self.world,position,velocity,{})
            if rest:break
        self.assertAlmostEqual(position[1],64.5);self.assertTrue(rest);self.assertEqual(velocity,(0.,0.,0.))


class AutomaticExperienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_collects_merged_shares_then_returns_to_idle(self):
        server=Server();world=server.create_instance('world',PlatformGenerator(radius=8),game_mode=0)
        vitals=VitalsModule();server.install(vitals);module=ExperienceModule(vitals,physics=False);server.install(module)
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='AutoXP';c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        h=c.play;h.instance=world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2;world.players.add(h.player)
        await server.events.emit(PlayerJoinEvent(h.player))
        try:
            with patch.object(module.rng,'randrange',return_value=2):
                batch=module.reserve(world,(7,7,7),h.player.position,velocity=(0.,0.,0.))
            self.assertEqual(len(batch.entities),1);self.assertEqual(batch.entities[0].count,3)
            batch.commit();worker=module._worker;started=asyncio.get_running_loop().time()
            await asyncio.wait_for(asyncio.shield(worker),2)
            self.assertGreaterEqual(asyncio.get_running_loop().time()-started,.18)
            self.assertEqual(vitals.get(h.player).experience,21);self.assertFalse(module.orbs)
            self.assertIsNone(module._worker);self.assertIsNone(module._timer);self.assertFalse(module._cooldowns)
        finally:
            await c.play.on_close();await c.close();await server.shutdown()

    async def test_real_expiry_stops_the_only_worker_and_releases_store(self):
        server=Server();world=server.create_instance('world');vitals=VitalsModule();server.install(vitals)
        module=ExperienceModule(vitals,physics=False,lifetime=.04);server.install(module)
        try:
            await module.award(world,7,(.5,64.,.5));worker=module._worker;self.assertIsNotNone(worker)
            await asyncio.wait_for(asyncio.shield(worker),1)
            self.assertFalse(module.orbs);self.assertIsNone(module._worker);self.assertIsNone(module._timer)
            self.assertFalse(module._watchers)
        finally:await server.shutdown()
