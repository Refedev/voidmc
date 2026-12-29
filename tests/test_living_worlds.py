"""World changes preserve living identity but invalidate source-world motion."""
import unittest
from unittest.mock import patch

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.end_portals import EndPortalModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.entity_age import EntityAgeModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vehicles import VehiclesModule
from mcserver.world.end_portal import END_ARRIVAL, EndPortalSquare
from test_end_portals import RETURN, end_world
from test_vitals import Clock


class LivingWorlds(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.home = self.server.create_instance('home',PlatformGenerator(radius=32))
        self.end = end_world(self.server)
        self.clock = Clock()
        self.owner = LivingEntitiesModule(clock=self.clock,auto_tick=False)
        self.owner_handle = self.server.install(self.owner)
        self.portals = EndPortalModule(self.home,self.end,entities=self.owner,clock=self.clock)
        self.portal_handle = self.server.install(self.portals)
        self.ring = EndPortalSquare((14,64,0))
        self.entry = (14.5,64.,.5)
        self.stone = interaction_data().by_name['stone'].default

    async def open(self):
        for pos,face in self.ring.frame():
            self.home.set_block(*pos,self.portals.geometry.frames[face][1])
        self.assertTrue(await self.portals.open_ring(self.ring.center))

    async def test_transfer_preserves_age_health_and_identity_and_clears_fall(self):
        motion = LivingPhysicsModule(self.owner,auto_tick=False)
        age = EntityAgeModule(self.owner,auto_tick=False)
        self.server.install(motion)
        self.server.install(age)
        pig = await self.owner.spawn(self.home,'pig',(.5,75.,.5),baby=True,rotation=(37.,12.))
        age.track(pig)
        motion.track(pig)
        motion.velocity(pig,(.1,-.7,.2))
        motion._bodies[pig].fall_distance = 12.
        await self.owner.damage(pig,3.)
        age_before = age.remaining_ticks(pig)
        seen = []
        self.owner.observe_cell_changes(lambda e,old,new:seen.append((old,new)))
        identity = pig.uuid,pig.entity_id
        self.assertTrue(await self.owner.transfer(pig,self.end,END_ARRIVAL))
        self.assertEqual((pig.uuid,pig.entity_id),identity)
        self.assertEqual(pig.health,17.)
        self.assertTrue(pig.baby)
        self.assertEqual(age.remaining_ticks(pig),age_before)
        self.assertEqual(pig.rotation,(37.,12.))
        self.assertEqual(pig.velocity,(0.,0.,0.))
        self.assertEqual(motion._bodies[pig].fall_distance,0.)
        self.assertEqual(self.owner._cells,{(self.end,6,0):{pig.entity_id}})
        self.assertEqual(seen,[((self.home,0,0),(self.end,6,0))])
        self.server.remove_instance(self.home)
        self.assertTrue(self.owner.contains(pig))

    async def test_invalid_target_has_no_partial_effect(self):
        pig = self.owner.create(self.home,'pig',self.entry)
        other = self.server.create_instance('old')
        self.server.remove_instance(other)
        self.assertFalse(await self.owner.transfer(pig,other,END_ARRIVAL))
        with self.assertRaises(ValueError):
            await self.owner.transfer(pig,self.end,(0.,float('nan'),0.))
        self.assertIs(pig.instance,self.home)
        self.assertEqual(pig.position,self.entry)
        self.assertEqual(self.owner._cells,{(self.home,0,0):{pig.entity_id}})

    async def test_open_under_stationary_and_return_after_delay(self):
        pig = self.owner.create(self.home,'pig',self.entry)
        self.assertIsNone(self.owner._end_portals)
        await self.open()
        self.assertIs(pig.instance,self.end)
        self.assertEqual(pig.position,END_ARRIVAL)
        self.assertTrue(await self.portals.open_exit(RETURN))
        await self.owner.move(pig,(96.5,49.,.5))
        self.assertIs(pig.instance,self.end)
        self.clock.advance(16.)
        await self.owner.move(pig,(96.6,49.,.5))
        self.assertIs(pig.instance,self.home)
        self.assertEqual(pig.position,self.home.spawn)
        self.assertFalse(self.portals._living_pending)
        self.assertIsNone(self.owner._worker)
        await self.owner.remove(pig)
        self.assertFalse(self.portals._living_delay)

    async def test_body_overlap_at_chunk_seam_and_excluded_boss(self):
        await self.open()
        boss = await self.owner.spawn(self.home,'wither',self.entry)
        cow = await self.owner.spawn(self.home,'cow',(16.2,64.,.5))
        self.assertIs(boss.instance,self.home)
        self.assertIs(cow.instance,self.end)
        self.assertNotIn((self.home,1,0),self.owner._cells)
        above = await self.owner.spawn(self.home,'pig',(14.5,64.75,.5))
        self.assertIs(above.instance,self.home)
        await self.owner.move(above,(14.5,64.74,.5))
        self.assertIs(above.instance,self.end)

    async def test_obstructed_landing_and_return_do_not_erase_blocks(self):
        await self.open()
        self.end.set_block(100,49,0,self.stone)
        pig = await self.owner.spawn(self.home,'pig',self.entry)
        self.assertIs(pig.instance,self.home)
        self.assertEqual(self.end.get_block(100,49,0),self.stone)
        self.assertTrue(await self.portals.open_exit(RETURN))
        self.home.set_block(0,64,0,self.stone)
        cow = await self.owner.spawn(self.end,'cow',(96.5,49.,.5))
        self.assertIs(cow.instance,self.end)
        self.assertFalse(self.portals._living_delay)

    async def test_batch_checks_platform_once_and_invalidates_on_mid_batch_edit(self):
        await self.open()
        self.assertIsNotNone(self.portals._landing(build=True))
        pigs = [self.owner.create(self.home,'pig',self.entry) for _ in range(64)]
        def obstruct(entity,old,new):
            if entity is pigs[31]:
                self.end.set_block(100,49,0,self.stone)
        self.owner.observe_cell_changes(obstruct)
        with patch.object(self.portals,'_landing',wraps=self.portals._landing) as check:
            await self.owner.refresh(instance=self.home)
            self.assertEqual(check.call_count,2)
        self.assertTrue(all(p.instance is self.end for p in pigs[:32]))
        self.assertTrue(all(p.instance is self.home for p in pigs[32:]))
        self.assertFalse(self.portals._living_pending)
        self.assertEqual(len(self.portals._living_delay),32)

    async def test_rider_and_mount_cannot_be_split(self):
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        vehicles = VehiclesModule(inventory,entities=self.owner,auto_tick=False)
        self.server.install(vehicles)
        await self.open()
        horse = self.owner.create(self.home,'horse',self.entry)
        vehicles._living_riders[horse] = [object()]
        try:
            await self.owner.refresh(instance=self.home)
            self.assertFalse(await self.owner.transfer(horse,self.end,END_ARRIVAL))
            self.assertIs(horse.instance,self.home)
            self.assertFalse(self.portals._living_delay)
        finally:
            vehicles._living_riders.pop(horse)

    async def test_removed_ring_clears_contacts_and_stops_tracking(self):
        await self.open()
        pig = self.owner.create(self.home,'pig',self.entry)
        self.assertIn(pig,self.portals._living_pending)
        self.home.set_blocks(((*cell,0,False) for cell in self.ring.interior()))
        self.assertFalse(self.portals._living_pending)
        self.assertIsNone(self.owner._end_portals)
        await self.owner.refresh(instance=self.home)
        self.assertIs(pig.instance,self.home)

    async def test_platform_callback_moving_candidate_cancels_stale_contact(self):
        await self.open()
        pig = self.owner.create(self.home,'pig',self.entry)
        async def move_away(event):
            if event.instance is self.end:
                await self.owner.move(pig,(.5,64.,.5))
        self.server.events.on(BlocksChangedEvent,move_away)
        await self.owner.refresh(instance=self.home)
        self.assertIs(pig.instance,self.home)
        self.assertEqual(pig.position,(.5,64.,.5))
        self.assertFalse(self.portals._living_pending)
        self.assertFalse(self.portals._living_delay)

    async def test_removed_entity_and_uninstalled_owner_release_pending_contacts(self):
        await self.open()
        pig = self.owner.create(self.home,'pig',self.entry)
        self.assertIn(pig,self.portals._living_pending)
        await self.owner.remove(pig)
        self.assertFalse(self.portals._living_pending)
        self.owner.create(self.home,'cow',self.entry)
        await self.owner_handle.aclose()
        self.assertFalse(self.portals._living_pending)
        self.assertIsNone(self.portals.entities)
        self.assertIsNone(self.owner._end_portals)
        self.assertTrue(await self.portals.open_exit(RETURN))

    async def test_player_only_portals_leave_entities_unchanged(self):
        self.portal_handle.uninstall()
        self.portals = EndPortalModule(self.home,self.end)
        self.server.install(self.portals)
        await self.open()
        pig = await self.owner.spawn(self.home,'pig',self.entry)
        self.assertIs(pig.instance,self.home)
        self.assertIsNone(self.owner._end_portals)
