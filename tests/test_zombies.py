import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from mcserver import PlayerDamageEvent,PlayerLeaveEvent,EntityDamageEvent,PlayerPositionEvent
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.zombies import ZombieModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader
from mcserver.world.navigation import GroundSearch
import test_entities as fixtures


class NavigationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.EntityStoreTests.asyncSetUp
    asyncTearDown=fixtures.EntityStoreTests.asyncTearDown

    def solve(self,search):
        for _ in range(1000):
            search.advance()
            if search.done:return search.path
        self.fail('unbounded search')

    async def test_path_detours_around_wall_and_releases_search_scratch(self):
        for z in range(-2,3):
            for y in (64,65,66):self.world.set_block(2,y,z,1)
        job=GroundSearch(self.world,(.5,64.,.5),(5.5,64.,.5),.6,1.95)
        path=self.solve(job)
        self.assertTrue(path);self.assertTrue(any(abs(point[2]-.5)>=3 for point in path))
        self.assertFalse(job.heap or job.cache or job.cost or job.parent or job.closed)

    async def test_small_node_budget_returns_partial_path(self):
        job=GroundSearch(self.world,(.5,64.,.5),(30.5,64.,.5),.6,1.95,limit=8)
        path=self.solve(job);self.assertTrue(path);self.assertLessEqual(len(path),8)
        self.assertLess(path[-1][0],30.5)

    async def test_ground_search_supports_full_block_rise_and_drops(self):
        self.world.set_block(1,64,0,1);self.world.set_block(2,64,0,1)
        job=GroundSearch(self.world,(.5,64.,.5),(2.5,65.,.5),.6,1.95)
        path=self.solve(job);self.assertTrue(any(p[1]==65. for p in path))


class ZombieTests(unittest.IsolatedAsyncioTestCase):
    player=fixtures.EntityStoreTests.player
    asyncTearDown=fixtures.EntityStoreTests.asyncTearDown
    async def asyncSetUp(self):
        await fixtures.EntityStoreTests.asyncSetUp(self)
        self.motion=LivingPhysicsModule(self.module,auto_tick=False);self.motion_handle=self.server.install(self.motion)
        self.vitals=VitalsModule(clock=self.clock);self.vitals_handle=self.server.install(self.vitals)
        self.zombies=ZombieModule(self.motion,self.vitals,auto_tick=False)
        self.ai_handle=self.server.install(self.zombies)

    def zombie(self,position=(1.5,64.,.5)):
        entity=self.module.create(self.world,'zombie',position);self.zombies.track(entity);return entity

    async def walk(self,count):
        for _ in range(count):
            await self.zombies.tick();await self.motion.step();self.clock.advance(.05)

    async def test_exact_native_defaults_are_registry_derived(self):
        d=self.zombies.data
        self.assertEqual((d['minecraft'],d['protocol']),('26.1',775))
        self.assertEqual((d['max_health'],d['attack_damage'],d['follow_range'],d['armor']),(20.,3.,35.,2.))
        self.assertEqual(d['movement_speed'],.23000000417232513)
        self.assertEqual(d['eye_height'],1.74)

    async def test_attack_native_damage_source_cooldown_and_difficulty(self):
        entity=self.zombie();player=await self.player();events=[]
        self.server.events.on(PlayerDamageEvent,lambda event:events.append(event.attacker))
        self.assertTrue(await self.zombies.attack(entity,player));self.assertEqual(self.vitals.get(player).health,17.)
        self.assertIs(events[0],entity);self.assertFalse(await self.zombies.attack(entity,player))
        self.clock.advance(1.01);self.vitals.difficulty=3
        self.assertTrue(await self.zombies.attack(entity,player));self.assertEqual(self.vitals.get(player).health,12.5)
        self.clock.advance(1.01);self.vitals.difficulty=0
        self.assertFalse(await self.zombies.attack(entity,player))

    async def test_creative_spectator_other_world_and_unacked_players_are_ignored(self):
        entity=self.zombie();a=await self.player();b=await self.player('Other',self.other)
        self.assertFalse(await self.zombies.attack(entity,b))
        for mode in (1,3):
            a.game_mode=mode;self.assertFalse(await self.zombies.attack(entity,a))
        a.game_mode=0;a._handler._confirmed_center=None
        self.assertFalse(await self.zombies.attack(entity,a));self.assertFalse(self.zombies._has_candidates())

    async def test_wall_and_vertical_hitbox_block_attack(self):
        entity=self.zombie((1.8,64.,.5));player=await self.player()
        self.world.set_block(1,65,0,1);self.assertFalse(await self.zombies.attack(entity,player))
        self.world.set_block(1,65,0,0);await self.module.move(entity,(1.5,66.,.5))
        self.assertFalse(await self.zombies.attack(entity,player))

    async def test_cancel_and_source_removed_during_damage_hook_prevent_hit(self):
        entity=self.zombie();player=await self.player()
        remove=self.server.events.on(PlayerDamageEvent,lambda event:setattr(event,'cancelled',True))
        self.assertFalse(await self.zombies.attack(entity,player));remove()
        async def retire(event):await self.module.remove(entity)
        self.server.events.on(PlayerDamageEvent,retire)
        self.assertFalse(await self.zombies.attack(entity,player));self.assertEqual(self.vitals.get(player).health,20.)
        self.assertFalse(self.zombies._brains)

    async def test_equipment_change_during_hook_prevents_old_armor_commit(self):
        entity=self.zombie();player=await self.player();equipment=[None]*6
        self.zombies.equipment=lambda player:tuple(equipment)
        self.server.events.on(PlayerDamageEvent,lambda event:equipment.__setitem__(0,object()))
        self.assertFalse(await self.zombies.attack(entity,player));self.assertEqual(self.vitals.get(player).health,20.)

    async def test_cancelled_publication_keeps_damage_and_cooldown(self):
        entity=self.zombie();player=await self.player()
        async def cancel(*a,**k):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',cancel):
            with self.assertRaises(asyncio.CancelledError):await self.zombies.attack(entity,player)
        self.assertEqual(self.vitals.get(player).health,17.);self.assertFalse(await self.zombies.attack(entity,player))

    async def test_pursuit_moves_by_physics_and_hits_player(self):
        entity=self.zombie((7.5,64.,.5));player=await self.player()
        await self.walk(150)
        self.assertLess(entity.position[0],3.);self.assertLess(self.vitals.get(player).health,20.)
        self.assertGreaterEqual(entity.position[1],64.)

    async def test_retaliation_only_after_committed_damage_and_leaving_clears_reference(self):
        entity=self.zombie((8.5,64.,.5));a=await self.player();b=await self.player('Beta')
        brain=self.zombies._brains[entity]
        remove=self.server.events.on(EntityDamageEvent,lambda event:setattr(event,'cancelled',True))
        await self.module.damage(entity,1.,attacker=b);self.assertIsNone(brain.target);remove()
        await self.module.damage(entity,1.,attacker=b);self.assertIs(brain.target,b)
        await self.server.events.emit(PlayerLeaveEvent(b));self.assertIsNone(brain.target)

    async def test_clear_releases_brain_capacity_without_idle_worker(self):
        entity=self.zombie();self.assertIsNone(self.zombies._worker)
        await self.module.clear();self.assertFalse(self.zombies._brains);self.assertFalse(self.zombies._order)
        self.assertIsNone(self.zombies._worker);self.zombie()

    async def test_worker_ends_when_player_leaves_and_parent_cleanup_removes_driver(self):
        entity=self.zombie((7.5,64.,.5));player=await self.player()
        self.zombies.auto_tick=True;self.zombies.resume();worker=self.zombies._worker
        self.assertIsNotNone(worker)
        player.connection.closing=True;await self.server.events.emit(PlayerLeaveEvent(player))
        await asyncio.wait_for(worker,1.);self.assertIsNone(self.zombies._worker)
        await self.motion_handle.aclose();self.assertFalse(self.zombies._active);self.assertIsNone(self.motion._driver)

    async def test_duplicate_driver_and_brain_budget_are_rejected(self):
        with self.assertRaises(ValueError):self.server.install(ZombieModule(self.motion,self.vitals))
        self.zombies.max_entities=1;self.zombie()
        extra=self.module.create(self.world,'zombie',(4.,64.,0.))
        with self.assertRaises(MemoryError):self.zombies.track(extra)
        pig=self.module.create(self.world,'pig',(6.,64.,0.))
        with self.assertRaises(ValueError):self.zombies.track(pig)

    async def test_failed_worker_can_resume_and_cancel_before_start_releases_handle(self):
        self.zombie((7.5,64.,.5));await self.player();self.zombies.auto_tick=True
        async def fail():raise ValueError('retry source')
        from mcserver.log import get_logger
        with patch.object(self.zombies,'tick',fail),self.assertLogs(get_logger('zombies'),level='ERROR'):
            self.zombies.resume();await self.zombies._worker
        self.assertIn('retry source',self.zombies.worker_error)
        self.zombies.resume();worker=self.zombies._worker;worker.cancel();await asyncio.gather(worker,return_exceptions=True)
        self.assertIsNone(self.zombies._worker);self.assertIn('CancelledError',self.zombies.worker_error)

    async def test_reentrant_parent_removal_during_damage_does_not_commit(self):
        entity=self.zombie();player=await self.player()
        self.server.events.on(PlayerDamageEvent,lambda event:self.vitals_handle.aclose())
        self.assertFalse(await asyncio.wait_for(self.zombies.attack(entity,player),1.))
        self.assertFalse(self.zombies._active);self.assertIsNone(self.motion._driver)

    async def test_physics_pursuit_routes_around_wall(self):
        entity=self.zombie((6.5,64.,.5));player=await self.player();await self.zombies.tick()
        # The zombie saw its target before it moved behind cover.
        for z in range(-1,2):
            for y in (64,65,66):self.world.set_block(3,y,z,1)
        brain=self.zombies._brains[entity];brain.search=None;brain.replan_at=0.
        await self.walk(320)
        self.assertLess(entity.position[0],3.);self.assertLess(self.vitals.get(player).health,20.)

    async def test_pursuit_jumps_one_block_rise(self):
        entity=self.zombie((5.5,64.,.5))
        for x in range(-1,4):
            for z in range(-4,5):self.world.set_block(x,64,z,1)
        player=await self.player();player._handler.y=65.
        highest=64.
        for _ in range(180):
            await self.walk(1);highest=max(highest,entity.position[1])
        self.assertGreaterEqual(highest,65.);self.assertLess(self.vitals.get(player).health,20.)

    async def test_sync_damage_modifier_retiring_attacker_prevents_hit(self):
        entity=self.zombie();player=await self.player()
        def retire(player,amount,kind):
            self.module._retire(entity);return amount
        self.vitals.add_damage_modifier(retire)
        self.assertFalse(await self.zombies.attack(entity,player));self.assertEqual(self.vitals.get(player).health,20.)

    async def test_dynamic_spawn_starts_after_replication_and_untrack_releases_brain(self):
        player=await self.player();self.zombies.auto_tick=True;entity=self.zombie((7.5,64.,.5))
        self.assertIsNone(self.zombies._worker)
        await self.module.refresh();self.assertIsNotNone(self.zombies._worker)
        self.motion.forget(entity);self.assertNotIn(entity,self.zombies._brains)
        await asyncio.wait_for(self.zombies._worker,1.)

    async def test_uninterested_player_event_does_not_iterate_all_world_players(self):
        from mcserver import PlayerViewEvent
        self.zombie();player=await self.player();player.game_mode=1;self.zombies.auto_tick=True
        class NoScan(set):
            def __iter__(self):raise AssertionError('unrelated player population scanned')
        original=self.world.players
        try:
            self.world.players=NoScan(original)
            self.zombies.on_player(PlayerViewEvent(player))
            self.assertIsNone(self.zombies._worker)
        finally:self.world.players=original


class ZombieTCPTests(unittest.IsolatedAsyncioTestCase):
    client=fixtures.EntityNetworkTests.client
    asyncTearDown=fixtures.EntityNetworkTests.asyncTearDown
    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        self.motion=LivingPhysicsModule(self.entities,auto_tick=False);self.motion_handle=self.server.install(self.motion)
        self.zombies=ZombieModule(self.motion,self.vitals,auto_tick=False)
        self.ai_handle=self.server.install(self.zombies);self.zombies.track(self.entity)

    async def test_tcp_damage_source_cause_id_and_health(self):
        client=await self.client();player=next(iter(self.world.players))
        await self.entities.move(self.entity,(1.5,64.,.5))
        start=len(client.packets);self.assertTrue(await self.zombies.attack(self.entity,player));await client.barrier()
        rows=[body for name,body in client.packets[start:] if name=='damage_event']
        self.assertTrue(rows);r=PacketReader(rows[-1]);self.assertEqual(r.read_varint(),player.entity_id)
        kind=r.read_varint();self.assertEqual(kind,self.server.registries.index_of('minecraft:damage_type','minecraft:mob_attack'))
        self.assertEqual((r.read_varint(),r.read_varint()),(self.entity.entity_id+1,self.entity.entity_id+1))
        self.assertFalse(r.read_bool());self.assertEqual(r.remaining(),0)
        self.assertEqual(self.vitals.get(player).health,17.)

    async def test_tcp_chase_publishes_motion_and_hits(self):
        client=await self.client();player=next(iter(self.world.players))
        await self.entities.move(self.entity,(6.5,64.,.5));start=len(client.packets)
        for _ in range(130):
            await self.zombies.tick();await self.motion.step();self.clock.advance(.05)
        await client.barrier()
        self.assertTrue(any(name=='sync_entity_position' for name,_ in client.packets[start:]))
        self.assertTrue(any(name=='update_health' for name,_ in client.packets[start:]))
        self.assertLess(self.vitals.get(player).health,20.)

    async def test_tcp_wall_and_hook_moved_source_prevent_damage(self):
        client=await self.client();player=next(iter(self.world.players))
        await self.entities.move(self.entity,(1.8,64.,.5));self.world.set_block(1,65,0,1)
        self.assertFalse(await self.zombies.attack(self.entity,player));self.world.set_block(1,65,0,0)
        async def move(event):await self.entities.move(self.entity,(15.,64.,.5))
        self.server.events.on(PlayerDamageEvent,move);self.assertFalse(await self.zombies.attack(self.entity,player))
        await client.barrier();self.assertEqual(self.vitals.get(player).health,20.)
