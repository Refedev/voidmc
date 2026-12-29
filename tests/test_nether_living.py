"""Bounded living contacts, dimension linking, stale exits and teardown."""
import asyncio
import unittest
from unittest.mock import patch

from mcserver import NetherGenerator, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.nether_portals import NetherPortalModule, PORTAL_RULES
from mcserver.world.nether_portal import PortalFrame
from test_portals import NETHER, outline
from test_vitals import Clock


ENTRY = PortalFrame((8, 65, 0), 'x', 2, 3)
EXIT = PortalFrame((1, 65, 0), 'z', 2, 3)
POINT = (9., 65., .5)


class LivingNetherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.home = self.server.create_instance('home', PlatformGenerator(radius=32))
        self.nether = self.server.create_instance('nether', **NETHER)
        self.owner = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.owner_handle = self.server.install(self.owner)
        self.portals = NetherPortalModule(self.home, self.nether, entities=self.owner,
                                          auto_tick=False, clock=self.clock)
        self.handle = self.server.install(self.portals)

    async def light(self, world, frame):
        outline(world, self.portals.geometry, frame)
        self.assertEqual(await self.portals.activate(world, frame.base), frame)

    async def pair(self):
        await self.light(self.home, ENTRY)
        await self.light(self.nether, EXIT)

    async def test_stationary_body_crosses_once_and_exit_contact_sleeps(self):
        self.portals.auto_tick = True
        pig = self.owner.create(self.home, 'pig', POINT, rotation=(30., 6.), baby=True)
        self.assertIsNone(self.owner._nether_portals)
        await self.light(self.nether, EXIT)
        await self.light(self.home, ENTRY)
        await asyncio.wait_for(self.portals._worker, 2.)
        self.assertIs(pig.instance, self.nether)
        self.assertEqual(pig.position, (1.5, 65., 1.))
        self.assertEqual(pig.rotation, (120., 6.))
        self.assertIsNone(self.portals._worker)
        self.clock.advance(30.)
        await self.owner.move(pig, (1.5, 65., 1.1))
        self.assertIsNone(self.portals._worker)
        await self.owner.move(pig, (3.5, 65., 1.))
        self.clock.advance(16.)
        await self.owner.move(pig, (1.5, 65., 1.))
        await asyncio.wait_for(self.portals._worker, 2.)
        self.assertIs(pig.instance, self.home)
        self.assertEqual(pig.position, POINT)
        self.assertFalse(self.portals._living_pending)
        await self.owner.remove(pig)
        self.assertFalse(self.portals._living_blocked)

    async def test_at_most_one_terrain_search_and_64_transfers_in_one_tick(self):
        await self.light(self.home, ENTRY)
        far = PortalFrame((240, 65, 0), 'x', 2, 3)
        await self.light(self.home, far)
        herd = [self.owner.create(self.home, 'pig', POINT) for _ in range(65)]
        distant = self.owner.create(self.home, 'pig', (241., 65., .5))
        with patch.object(self.portals, '_build_exit', wraps=self.portals._build_exit) as build:
            await self.portals.tick()
            self.assertEqual(build.await_count, 1)
            self.assertEqual(sum(mob.instance is self.nether for mob in herd), 64)
            self.assertEqual(len(self.portals._living_pending), 2)
            await self.portals.tick()
            self.assertEqual(build.await_count, 2)
        self.assertIs(distant.instance, self.nether)
        self.assertEqual(distant.position, (31., 65., .5))
        self.assertTrue(all(mob.instance is self.nether for mob in herd))
        self.assertFalse(self.portals._living_pending)

    async def test_two_distant_entries_defer_second_build(self):
        await self.light(self.home, ENTRY)
        await self.light(self.home, PortalFrame((-240, 65, 0), 'z', 2, 3))
        first = self.owner.create(self.home, 'pig', POINT)
        second = self.owner.create(self.home, 'pig', (-239.5, 65., 1.))
        await self.portals.tick()
        self.assertIs(first.instance, self.nether)
        self.assertIs(second.instance, self.home)
        self.assertIn(second, self.portals._living_pending)
        await self.portals.tick()
        self.assertIs(second.instance, self.nether)
        self.assertEqual(second.position, (-29.5, 65., 1.))

    async def test_index_finds_far_edge_of_wide_frame_once_across_negative_chunks(self):
        frame = PortalFrame((-47, 65, -16), 'x', 21, 3)
        await self.light(self.nether, frame)
        for i in range(12):
            await self.light(self.nether, PortalFrame((100+i*8, 65, 100), 'x', 2, 3))
        bounds = self.portals._bounds(self.nether)
        self.assertEqual(list(self.portals._nearby_frames(self.nether, -11., -16., 16)), [frame])
        self.assertEqual(self.portals._existing_exit(self.nether, (-11.,65.,-16.), bounds), frame)
        self.assertIsNone(self.portals._existing_exit(self.nether, (-10.9,65.,-16.), bounds))

    async def test_too_large_candidate_and_boss_do_not_build_new_frames(self):
        await self.pair()
        ghast = self.owner.create(self.home, 'ghast', POINT)
        boss = self.owner.create(self.home, 'wither', POINT)
        await self.portals.tick()
        self.assertIs(ghast.instance, self.home)
        self.assertIs(boss.instance, self.home)
        self.assertFalse(self.portals._has_work())
        self.assertEqual(self.portals.frames(self.nether), (EXIT,))

    async def test_movement_in_same_cell_cancels_waiting_contact_and_releases_refs(self):
        await self.pair()
        pig = self.owner.create(self.home, 'pig', POINT)
        await self.owner.move(pig, (9., 65., 3.))
        self.assertFalse(self.portals._living_pending)
        await self.owner.move(pig, POINT)
        self.assertIn(pig, self.portals._living_pending)
        self.server.remove_instance(self.nether)
        self.assertFalse(self.portals._living_pending)
        self.assertIsNone(self.owner._nether_portals)
        await self.portals.tick()
        self.assertIs(pig.instance, self.home)

    async def test_generated_lava_ocean_shares_failed_search_without_carving(self):
        await self.handle.aclose()
        self.server.remove_instance(self.nether)
        self.nether = self.server.create_instance('nether', NetherGenerator(), **NETHER)
        portals = self.portals = NetherPortalModule(self.home, self.nether, entities=self.owner,
                                                     auto_tick=False, clock=self.clock)
        self.server.install(portals)
        # Same lava field as the player portal test. A mob must not replace it.
        frame = PortalFrame((174*8, 75, -145*8), 'x', 2, 3)
        await self.light(self.home, frame)
        point = (174*8+1., 75., -145*8+.5)
        herd = [self.owner.create(self.home, 'pig', point) for _ in range(128)]
        with patch.object(portals, '_build_exit', wraps=portals._build_exit) as build:
            await portals.tick()
            self.assertEqual(len(portals._living_pending), 64)
            await portals.tick()
            self.assertEqual(build.await_count, 1)
        self.assertFalse(portals._has_work())
        self.assertIsNone(portals._failed_site)
        self.assertEqual(self.nether.modified_chunk_count, 0)
        self.assertTrue(all(pig.instance is self.home for pig in herd))

    async def test_new_exit_after_failed_search_is_used_by_remaining_contacts(self):
        await self.light(self.home, ENTRY)
        herd = [self.owner.create(self.home, 'pig', POINT) for _ in range(65)]
        with patch.object(self.portals, '_build_exit', return_value=None):
            await self.portals.tick()
        self.assertIsNotNone(self.portals._failed_site)
        await self.light(self.nether, EXIT)
        await self.portals.tick()
        self.assertIs(herd[-1].instance, self.nether)
        self.assertIsNone(self.portals._failed_site)

    async def test_cross_chunk_overlap_and_wide_body_clearance(self):
        frame = PortalFrame((14, 65, 0), 'x', 2, 3)
        await self.light(self.home, frame)
        await self.light(self.nether, EXIT)
        pig = self.owner.create(self.home, 'pig', (16.2, 65., .5))
        horse = self.owner.create(self.home, 'horse', (15., 65., .5))
        self.nether.set_block(2, 65, 1, interaction_data().by_name['stone'].default)
        await self.portals.tick()
        self.assertIs(pig.instance, self.nether)
        self.assertIs(horse.instance, self.home)
        self.nether.set_block(2, 65, 1, 0)
        await self.owner.move(horse, (15.1, 65., .5))
        await self.portals.tick()
        self.assertIs(horse.instance, self.nether)
        self.assertEqual(horse.position[0], 1.5)

    async def test_broken_or_abandoned_contact_cannot_move_a_mob(self):
        await self.pair()
        pig = self.owner.create(self.home, 'pig', POINT)
        cow = self.owner.create(self.home, 'cow', POINT)
        await self.owner.move(pig, (.5, 65., .5))
        self.assertNotIn(pig, self.portals._living_pending)
        self.home.set_block(*ENTRY.cell(-1, 0), 0)
        await self.portals.tick()
        self.assertIs(pig.instance, self.home)
        self.assertIs(cow.instance, self.home)
        self.assertFalse(self.portals._living_pending)
        self.assertFalse(self.portals._living_blocked)

    async def test_build_callback_invalidates_origin_and_never_carves_when_blocked(self):
        await self.light(self.home, ENTRY)
        pig = self.owner.create(self.home, 'pig', POINT)
        async def changed(event):
            if event.instance is self.nether:
                await self.owner.move(pig, (.5, 64., .5))
        self.server.events.on(BlocksChangedEvent, changed)
        with patch.object(self.portals, '_exit_site', return_value=None):
            await self.portals.tick()
        self.assertFalse(self.portals.frames(self.nether))
        self.assertEqual(self.nether.modified_chunk_count, 0)
        await self.owner.move(pig, (9.1, 65., .5))
        await self.portals.tick()
        self.assertTrue(self.portals.frames(self.nether))
        self.assertIs(pig.instance, self.home)
        self.assertEqual(pig.position, (.5, 64., .5))
        self.assertFalse(self.portals._living_blocked)

    async def test_rule_reenable_rechecks_occupant_and_owner_close_detaches(self):
        rules = GameRulesModule(extra_rules=PORTAL_RULES)
        self.server.install(rules)
        await self.pair()
        await rules.set(self.home, PORTAL_RULES[0], False)
        mob = self.owner.create(self.home, 'cow', POINT)
        self.assertFalse(self.portals._living_pending)
        await rules.set(self.home, PORTAL_RULES[0], True)
        self.assertIn(mob, self.portals._living_pending)
        await self.portals.tick()
        self.assertIs(mob.instance, self.nether)
        self.owner.create(self.home, 'pig', POINT)
        await self.owner_handle.aclose()
        self.assertFalse(self.portals._living_pending)
        self.assertFalse(self.portals._living_blocked)
        self.assertIsNone(self.owner._nether_portals)
        self.assertIsNone(self.portals.entities)

    async def test_default_player_only_and_uninstall(self):
        await self.pair()
        pig = self.owner.create(self.home, 'pig', POINT)
        await self.handle.aclose()
        self.assertIsNone(self.owner._nether_portals)
        self.assertFalse(self.portals._living_pending)
        self.portals = NetherPortalModule(self.home, self.nether, auto_tick=False)
        self.server.install(self.portals)
        await self.portals.activate(self.home, ENTRY.base)
        await self.portals.activate(self.nether, EXIT.base)
        await self.portals.tick()
        self.assertIs(pig.instance, self.home)
