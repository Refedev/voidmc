"""Rail joins, free movement, fluid surfaces and automatic vehicle sleep."""
import asyncio
import math
import unittest

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vehicles import VehiclesModule, _BOAT_SIZE, _MINECART_SIZE
from mcserver.world.fire import fluid_height


class VehicleMotion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance("track", PlatformGenerator(radius=32))
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        self.vehicles = VehiclesModule(inventory, auto_tick=False)
        self.server.install(self.vehicles)
        self.blocks = interaction_data().by_name

    def rail(self, x, y, z, shape):
        if y > 64:
            self.world.set_block(x, y-1, z, self.blocks["stone"].default)
        self.world.set_block(x, y, z, self.blocks["rail"].state(shape=shape))

    async def test_bend_keeps_distance_and_centers_in_both_directions(self):
        self.rail(-2, 64, -1, "east_west")
        self.rail(-1, 64, -1, "south_west")
        self.rail(-1, 64, 0, "north_south")
        east = await self.vehicles.spawn_vehicle(self.world, "minecart", (-1.25, 64.0625, -.5))
        north = await self.vehicles.spawn_vehicle(self.world, "minecart", (-.5, 64.0625, .25))
        east.vx, north.vz = .38, -.38
        await self.vehicles.step()
        excess = (.38*.96-.25)/math.sqrt(2.)
        self.assertAlmostEqual(east.x, -1.+excess)
        self.assertAlmostEqual(east.z, -.5+excess)
        self.assertAlmostEqual(north.x, -.5-excess)
        self.assertAlmostEqual(north.z, -excess)
        for _ in range(2):
            await self.vehicles.step()
        self.assertEqual((east.x, east.vx), (-.5, 0.))
        self.assertEqual((north.z, north.vz), (-.5, 0.))
        self.assertGreater(east.z, 0.)
        self.assertLess(north.x, -1.)

    async def test_ramp_is_continuous_uphill_and_downhill(self):
        self.rail(0, 64, 0, "east_west")
        self.rail(1, 64, 0, "ascending_east")
        self.rail(2, 65, 0, "east_west")
        up = await self.vehicles.spawn_vehicle(self.world, "minecart", (.75, 64.0625, .5))
        down = await self.vehicles.spawn_vehicle(self.world, "minecart", (2.25, 65.0625, .5))
        up.vx, down.vx = .38, -.38
        for _ in range(5):
            await self.vehicles.step()
            for cart in (up, down):
                self.assertAlmostEqual(cart.y, 64.0625+min(1., max(0., cart.x-1)))
        self.assertGreater(up.x, 2.)
        self.assertLess(down.x, 1.)

    async def test_wall_stops_rail_cart_free_cart_and_boat_at_body_edge(self):
        self.rail(0, 64, 0, "east_west")
        for z, kind, width in ((0, "minecart", _MINECART_SIZE[0]),
                               (3, "minecart", _MINECART_SIZE[0]),
                               (6, "oak_boat", _BOAT_SIZE[0])):
            with self.subTest(z=z):
                self.world.set_block(1, 64, z, self.blocks["stone"].default)
                obj = await self.vehicles.spawn_vehicle(self.world, kind, (.25, 64.0625 if z == 0 else 64., z+.5))
                obj.vx = .38
                await self.vehicles.step()
                self.assertAlmostEqual(obj.x, 1.-width/2)
                self.assertEqual(obj.vx, 0.)

    async def test_horizontal_motion_clears_lower_slab_at_its_top(self):
        slab = self.blocks["stone_slab"].state(type="bottom", waterlogged=False)
        for x in (0, 1):
            self.world.set_block(x, 64, 0, slab)
        cart = await self.vehicles.spawn_vehicle(self.world, "minecart", (.8, 64.5, .5))
        cart.vx = .35
        await self.vehicles.step()
        self.assertGreater(cart.x, 1.)
        self.assertEqual(cart.y, 64.5)

    async def test_falling_and_submerged_boats_settle_without_overshoot(self):
        water = self.blocks["water"]
        self.world.set_block(0, 64, 0, water.state(level=7), fluid=True)
        self.world.set_block(3, 64, 0, water.default, fluid=True)
        self.world.set_block(3, 65, 0, water.default, fluid=True)
        falling = await self.vehicles.spawn_vehicle(self.world, "oak_boat", (.5, 65.1, .5))
        falling.vy = -.8
        submerged = await self.vehicles.spawn_vehicle(self.world, "bamboo_raft", (3.5, 64., .5))
        for _ in range(36):
            await self.vehicles.step()
            self.assertGreaterEqual(falling.y, 64.+fluid_height(1, 0))
            self.assertLessEqual(submerged.y, 65.+fluid_height(8, 0))
        self.assertEqual(falling.y, 64.+fluid_height(1, 0))
        self.assertEqual(submerged.y, 65.+fluid_height(8, 0))
        self.assertEqual((falling.vy, submerged.vy), (0., 0.))

    async def test_water_level_change_wakes_only_affected_boat(self):
        self.vehicles.auto_tick = True
        water = self.blocks["water"]
        self.world.set_block(0, 64, 0, water.state(level=5), fluid=True)
        boat = await self.vehicles.spawn_vehicle(self.world, "oak_boat", (.5, 64., .5))
        await self.vehicles.spawn_vehicle(self.world, "oak_boat", (3.5, 64., .5))
        await asyncio.wait_for(self.vehicles._worker, 2.)
        self.assertEqual(boat.y, 64.+fluid_height(3, 0))
        self.world.set_block(0, 64, 0, water.state(level=7), fluid=True)
        self.assertEqual(list(self.vehicles._awake.values()), [boat])
        await asyncio.wait_for(self.vehicles._worker, 2.)
        self.assertEqual(boat.y, 64.+fluid_height(1, 0))
        self.assertIsNone(self.vehicles._worker)

    async def test_derailed_furnace_finishes_fuel_and_sleeps(self):
        self.vehicles.auto_tick = True
        cart = await self.vehicles.spawn_vehicle(self.world, "furnace_minecart", (.5, 64., .5))
        cart.fuel_ticks = 2
        await asyncio.wait_for(self.vehicles._worker, 2.)
        self.assertEqual(cart.fuel_ticks, 0)
        self.assertIsNotNone(cart.parked_at)
        self.assertIsNone(self.vehicles._worker)

    async def test_reject_nonfinite_or_out_of_world_spawn_before_registration(self):
        for pos in ((math.nan, 64., 0.), (0., self.world.encoder.min_y-1., 0.), (0., 64., math.inf)):
            self.assertIsNone(await self.vehicles.spawn_vehicle(self.world, "minecart", pos))
        self.assertFalse(self.vehicles._vehicles)
