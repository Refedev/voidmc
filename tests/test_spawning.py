import asyncio
import unittest
from unittest.mock import patch

from mcserver import NaturalSpawnEvent,PlayerLeaveEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.lighting import LightingModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.zombies import ZombieModule
from mcserver.modules.spawning import ZombieSpawningModule
from mcserver.modules.weather import WeatherModule
import test_entities as fixtures


class Lottery:
    def randrange(self,total):return 31 if total==32 else 0
    def randint(self,low,high):return high
    def choice(self,values):return values[0]


class SpawningTests(unittest.IsolatedAsyncioTestCase):
    player=fixtures.EntityStoreTests.player
    asyncTearDown=fixtures.EntityStoreTests.asyncTearDown
    async def asyncSetUp(self):
        await fixtures.EntityStoreTests.asyncSetUp(self)
        self.motion=LivingPhysicsModule(self.module,auto_tick=False);self.motion_handle=self.server.install(self.motion)
        self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.zombies=ZombieModule(self.motion,self.vitals,auto_tick=False);self.zombie_handle=self.server.install(self.zombies)
        self.light=LightingModule(self.world,self.other);self.light_handle=self.server.install(self.light)
        self.spawn=ZombieSpawningModule(self.zombies,self.light,self.world,max_entities=2,max_per_instance=2,
            auto_tick=False,random_source=Lottery())
        self.spawn_handle=self.server.install(self.spawn);self.world.time_of_day=18000

    async def test_night_candidate_uses_real_light_and_creates_tracked_zombie(self):
        player=await self.player();entity=await self.spawn.try_spawn(player,(30,64,0))
        self.assertIsNotNone(entity);self.assertEqual(entity.position,(30.5,64.,.5))
        self.assertTrue(self.motion.tracked(entity));self.assertIn(entity,self.zombies._brains)
        self.assertEqual(entity.health,20.);self.assertEqual(self.spawn._pending,0);self.assertFalse(self.spawn._reserved)

    async def test_daylight_and_torch_light_reject_without_entities(self):
        player=await self.player();self.world.time_of_day=6000
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        self.world.time_of_day=18000
        self.world.set_block(29,65,0,interaction_data().by_name['torch'].default)
        sky,block=await self.light.levels(self.world,30,64,0)
        self.assertEqual(sky,15);self.assertGreater(block,0)
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)));self.assertFalse(self.module.entities)

    async def test_thunder_enables_native_daytime_light_test_and_is_rechecked(self):
        player = await self.player()
        self.world.time_of_day = 6000
        weather = WeatherModule(auto=False, clock=self.clock)
        self.server.install(weather)
        await weather.set_weather(self.world, 'rain', immediate=True)
        self.assertIsNone(await self.spawn.try_spawn(player, (30, 64, 0)))
        await weather.set_weather(self.world, 'thunder', immediate=True)

        async def clear(_):
            await weather.set_weather(self.world, immediate=True)

        remove = self.server.events.on(NaturalSpawnEvent, clear)
        self.assertIsNone(await self.spawn.try_spawn(player, (30, 64, 0)))
        remove()
        await weather.set_weather(self.world, 'thunder', immediate=True)
        self.assertIsNotNone(await self.spawn.try_spawn(player, (30, 64, 0)))

    async def test_creative_peaceful_unacked_and_other_instance_reject(self):
        player=await self.player();player.game_mode=1
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)));player.game_mode=0
        self.vitals.difficulty=0;self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)));self.vitals.difficulty=2
        player._handler._confirmed_center=None
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        other=await self.player('Beta',self.other)
        self.assertIsNone(await self.spawn.try_spawn(other,(30,64,0)))

    async def test_player_world_spawn_and_far_distance_guards(self):
        player=await self.player();player._handler.x=20
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        player._handler.x=-30;self.world.spawn=(30.,64.,0.)
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        self.world.spawn=(.5,64.,.5);player._handler.x=-110
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))

    async def test_unsupported_biome_water_and_body_collision_reject(self):
        player=await self.player()
        self.world.set_biome(30,64,0,self.world.encoder.biome_ids['minecraft:mushroom_fields'])
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        self.world.set_biome(30,64,0,self.world.encoder.biome_ids['minecraft:plains'])
        self.world.set_block(30,65,0,1)
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        self.world.set_block(30,65,0,0);self.world.set_block(30,64,0,interaction_data().by_name['water'].default,fluid=True)
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))

    async def test_cancellation_and_changed_proposal_release_reservation(self):
        player=await self.player();remove=self.server.events.on(NaturalSpawnEvent,lambda event:setattr(event,'cancelled',True))
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)));remove()
        self.server.events.on(NaturalSpawnEvent,lambda event:setattr(event,'position',(29,64,0)))
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))
        self.assertEqual(self.spawn._pending,0);self.assertFalse(self.spawn._reserved or self.module.entities)

    async def test_day_change_and_light_edit_during_hook_reject_stale_plan(self):
        player=await self.player();remove=self.server.events.on(NaturalSpawnEvent,lambda event:setattr(self.world,'time_of_day',6000))
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)));remove();self.world.time_of_day=18000
        self.server.events.on(NaturalSpawnEvent,lambda event:self.world.set_block(31,65,0,interaction_data().by_name['torch'].default))
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)));self.assertFalse(self.module.entities)

    async def test_concurrent_candidates_reserve_one_slot_before_await(self):
        player=await self.player();self.spawn.max_entities=1;entered=asyncio.Event();release=asyncio.Event()
        async def pause(event):entered.set();await release.wait()
        self.server.events.on(NaturalSpawnEvent,pause)
        first=asyncio.create_task(self.spawn.try_spawn(player,(30,64,0)))
        try:
            await asyncio.wait_for(entered.wait(),2.)
            self.assertIsNone(await self.spawn.try_spawn(player,(-30,64,0)))
            self.assertEqual(self.spawn._pending,1)
        finally:release.set()
        self.assertIsNotNone(await first);self.assertEqual(len(self.spawn._owned),1)

    async def test_existing_manual_zombie_counts_toward_local_cap(self):
        player=await self.player();self.spawn.max_per_instance=1
        self.module.create(self.world,'zombie',(3.,64.,0.))
        self.assertIsNone(await self.spawn.try_spawn(player,(30,64,0)))

    async def test_source_parent_removed_in_hook_prevents_commit(self):
        player=await self.player()
        self.server.events.on(NaturalSpawnEvent,lambda event:self.zombie_handle.aclose())
        self.assertIsNone(await asyncio.wait_for(self.spawn.try_spawn(player,(30,64,0)),2.))
        self.assertFalse(self.spawn._active);self.assertEqual(self.spawn._pending,0);self.assertFalse(self.module.entities)

    async def test_cancelled_light_wait_releases_capacity(self):
        player=await self.player();entered=asyncio.Event();wait=asyncio.Event()
        async def block(*a):entered.set();await wait.wait()
        with patch.object(self.light,'levels',block):
            task=asyncio.create_task(self.spawn.try_spawn(player,(30,64,0)))
            await entered.wait();task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(self.spawn._pending,0);self.assertFalse(self.spawn._reserved or self.module.entities)

    async def test_cancelled_publication_keeps_committed_entity(self):
        player=await self.player()
        async def cancel(**kw):raise asyncio.CancelledError()
        with patch.object(self.module,'refresh',cancel):
            with self.assertRaises(asyncio.CancelledError):await self.spawn.try_spawn(player,(30,64,0))
        self.assertEqual(len(self.spawn._owned),1);self.assertEqual(len(self.module.entities),1)
        self.assertEqual(self.spawn._pending,0)

    async def test_manual_remove_and_death_release_owned_capacity(self):
        player=await self.player();entity=await self.spawn.try_spawn(player,(30,64,0))
        await self.module.remove(entity);self.assertFalse(self.spawn._owned)
        entity=await self.spawn.try_spawn(player,(30,64,0));await self.module.damage(entity,100)
        self.assertFalse(self.spawn._owned)

    async def test_despawn_only_owned_and_module_removal_preserves_manual_entities(self):
        player=await self.player();owned=await self.spawn.try_spawn(player,(30,64,0))
        manual=self.module.create(self.world,'pig',(2.5,64.,.5))
        player._handler.x=-150;await self.spawn.tick()
        self.assertFalse(owned.alive);self.assertTrue(manual.alive)
        await self.spawn_handle.aclose();self.assertTrue(manual.alive)

    async def test_seeded_group_scans_height_range_and_spawns_without_direct_candidate(self):
        await self.player()
        self.spawn.radius=32
        class GroupLottery(Lottery):
            axis=0
            def randint(self,low,high):
                if low==-32 and high==32:
                    axis=self.axis;self.axis+=1
                    return 0 if axis%2 else (30 if (axis//2)%2==0 else -30)
                if low==-64:
                    if high != 64:raise AssertionError('expected first free Y above stone')
                    return high
                if low<0:return 0
                return high
        self.spawn.random=GroupLottery();self.assertEqual(await self.spawn.tick(),2)
        self.assertEqual(len(self.spawn._owned),2)

    async def test_wildlife_uses_day_night_thunder_and_native_threshold(self):
        from mcserver.modules.wildlife import WildlifeSpawningModule

        class SurfaceRoll(Lottery):
            threshold = 4
            sky_roll = 31

            def randint(self, low, high):
                return self.threshold if low == 0 else high

            def randrange(self, total):
                return self.sky_roll if total == 32 else 0

            def random(self):
                return .25

        player = await self.player()
        roll = SurfaceRoll()
        wildlife = WildlifeSpawningModule(self.module, self.world, lighting=self.light,
                                         auto_tick=False, random_source=roll)
        self.server.install(wildlife)
        weather = WeatherModule(auto=False, clock=self.clock)
        self.server.install(weather)

        async def attempt():
            return await wildlife._try_monster_or_ambient(player, self.world, 30, 0, wildlife._counts(self.world))

        self.world.time_of_day = 6000
        self.assertEqual(await attempt(), 0)  # no prepared lighting
        self.assertEqual(await self.light.levels(self.world, 30, 64, 0), (15, 0))
        self.assertEqual(await attempt(), 0)
        await weather.set_weather(self.world, 'thunder', immediate=True)
        self.assertEqual(await attempt(), 0)  # 15 - 10 > 4
        roll.threshold = 5
        self.assertEqual(await attempt(), 1)
        await self.module.remove(next(iter(wildlife._owned)))
        await weather.set_weather(self.world, 'clear', immediate=True)
        self.world.time_of_day = 18000
        roll.threshold = 3
        self.assertEqual(await attempt(), 0)
        roll.threshold = 4
        roll.sky_roll = 14
        self.assertEqual(await attempt(), 0)
        roll.sky_roll = 15
        self.light.cache.clear()
        self.assertEqual(await attempt(), 1)
        entity, = wildlife._owned
        self.assertEqual(entity.kind.name, 'spider')
        await self.module.remove(entity)

        async def stale(*args):
            self.world.set_block(30, 64, 0, 1)
            return 15, 0

        with patch.object(self.light, 'levels', stale):
            self.assertEqual(await attempt(), 0)
        self.assertFalse(wildlife._owned)
        self.world.set_block(30, 64, 0, 0)
        self.world.set_block(29, 65, 0, interaction_data().by_name['torch'].default)
        self.assertEqual(await attempt(), 0)
        self.assertGreater((await self.light.levels(self.world, 30, 64, 0))[1], 0)
        self.assertEqual(await attempt(), 0)

    async def test_wildlife_respects_edited_quart(self):
        from mcserver import LandscapeGenerator
        from mcserver.modules.wildlife import WildlifeSpawningModule
        wildlife = WildlifeSpawningModule(self.module, self.world, lighting=self.light, auto_tick=False)
        self.server.install(wildlife)
        self.world.generator = LandscapeGenerator(42)
        self.world.invalidate()
        pos = (30, 64, 0)
        self.assertNotEqual(wildlife._biome_name(self.world, *pos), 'minecraft:snowy_plains')
        self.world.set_biome(*pos, self.world.encoder.biome_ids['minecraft:snowy_plains'])
        self.assertEqual(wildlife._biome_name(self.world, *pos), 'minecraft:snowy_plains')

    async def test_worker_is_lazy_and_stops_after_last_player_leaves(self):
        self.assertIsNone(self.spawn._worker);player=await self.player()
        await self.spawn.try_spawn(player,(30,64,0));self.spawn.auto_tick=True;self.spawn.resume();worker=self.spawn._worker
        player.connection.closing=True;await self.server.events.emit(PlayerLeaveEvent(player))
        await asyncio.wait_for(worker,2.);self.assertIsNone(self.spawn._worker);self.assertFalse(self.spawn._owned)

    async def test_duplicate_policy_and_bad_setup_do_not_leave_provider_hooks(self):
        with self.assertRaises(ValueError):self.server.install(ZombieSpawningModule(self.zombies,self.light,self.world))
        self.assertIs(self.zombies._natural_spawner,self.spawn)
        await self.spawn_handle.aclose();self.assertIsNone(self.zombies._natural_spawner)

    async def test_provider_close_while_external_light_request_is_waiting(self):
        player=await self.player();entered=asyncio.Event();release=asyncio.Event()
        async def delayed(*args):entered.set();await release.wait();raise RuntimeError('lighting closed')
        with patch.object(self.light,'levels',delayed):
            task=asyncio.create_task(self.spawn.try_spawn(player,(30,64,0)))
            await entered.wait();await self.spawn_handle.aclose();release.set()
            self.assertIsNone(await task)
        self.assertEqual(self.spawn._pending,0);self.assertFalse(self.spawn._reserved)

    async def test_reentrant_removal_from_spawn_writer_does_not_deadlock(self):
        from mcserver.protocol.packets.entities import SpawnEntity
        player=await self.player();original=fixtures.Connection.send
        async def send(connection,packet):
            if isinstance(packet,SpawnEntity):await self.spawn_handle.aclose()
            else:await original(connection,packet)
        with patch.object(fixtures.Connection,'send',send):
            await asyncio.wait_for(self.spawn.try_spawn(player,(30,64,0)),2.)
        self.assertTrue(player.connection.closing);self.assertFalse(self.spawn._owned or self.module.entities)
        self.assertEqual(self.spawn._pending,0)

    async def test_foreign_cancel_before_worker_start_can_resume(self):
        await self.player();self.spawn.auto_tick=True;self.spawn.resume();worker=self.spawn._worker
        worker.cancel();await asyncio.gather(worker,return_exceptions=True)
        self.assertIsNone(self.spawn._worker);self.assertIn('CancelledError',self.spawn.worker_error)
        self.spawn.resume();self.assertIsNotNone(self.spawn._worker);await self.spawn_handle.aclose()


class HeightTests(unittest.TestCase):
    def test_surface_height_ignores_all_air_aliases_and_follows_edits(self):
        from mcserver.world.blocks import ChunkBlocks,AIR_STATES
        blocks=ChunkBlocks();self.assertEqual(blocks.get_height(0,0),-64)
        for offset,air in enumerate(AIR_STATES):blocks.set_block(0,100+offset,0,air)
        blocks.set_block(0,63,0,1);self.assertEqual(blocks.get_height(0,0),64)
        blocks.set_block(0,63,0,0);self.assertEqual(blocks.get_height(0,0),-64)
