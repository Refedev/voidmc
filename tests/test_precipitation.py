import json
import math
from pathlib import Path
import struct
import unittest

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import BlockInteractionRules
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.precipitation import PrecipitationModule
from mcserver.modules.weather import WeatherModule
from mcserver.protocol.buffer import PacketReader
from mcserver.world.experience import f32
from mcserver.world.precipitation import FILL, precipitation_data
from mcserver.world.weather_climate import NONE, RAIN, SNOW, climate_data

from test_interactions import parse_changes
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/precipitation_native.json').read_bytes())


class Draws:
    def __init__(self, *values):
        self.values = list(values)

    def random(self):
        return self.values.pop(0) if self.values else .999999

    def randrange(self, bound):
        assert bound == 16
        return 0


class NativePrecipitationTests(unittest.TestCase):
    def test_native_freeze_snow_and_cauldron_boundaries(self):
        data = precipitation_data()
        for row in NATIVE['samples']:
            floor, top, enclosed, temp, wet, rain, light, limit, bits, final_floor, final_top = row
            with self.subTest(row=row):
                draw = struct.unpack('>f', struct.pack('>I', bits))[0]
                cold = f32(temp) < f32(.15)
                kind = (SNOW if cold else RAIN) if wet and rain else NONE
                # The native probe captures the direct setBlock calls. The real
                # instance also applies the dirt's snowy neighbor property.
                if top != final_top:
                    final_floor = data.snow_cover(final_floor, final_top)
                self.assertEqual(data.outcome(floor, top, freeze=cold, snow=kind == SNOW, floor_kind=kind,
                    neighbours=enclosed, lights=(light, light), limit=limit, draw=lambda: draw), (final_floor, final_top))

    def test_native_sampling_speed_and_snow_state_ids(self):
        data = precipitation_data()
        for speed, draw, trials, bounds in NATIVE['cadence']:
            self.assertEqual(bounds, [48] * speed)
            self.assertEqual(trials, speed if draw == 0 else 0)
        self.assertEqual(data.next_trial(12, 2, 3, 0.), (12, 2))
        self.assertEqual(data.next_trial(12, 3, 3, 0.), (13, 0))
        roll = -math.expm1(math.log1p(-1/48)*47.5)
        self.assertEqual(data.next_trial(12, 0, 3, roll), (27, 2))
        self.assertEqual(data.ice, NATIVE['ice'])
        self.assertEqual((data.snow[0], data.snow[-1]), tuple(NATIVE['snow']))

    def test_warm_palettes_need_only_fillable_cauldron_candidates(self):
        server = Server()
        world = server.create_instance('warm', PlatformGenerator(radius=32))
        profiles = climate_data().profiles(server)
        data = precipitation_data()
        self.assertEqual(data.survey(world.encoder, world.chunk(0, 0).section_data, profiles, 63), 0)
        blocks = interaction_data().by_name
        world.set_block(0, 63, 0, blocks['water_cauldron'].state(level=1))
        self.assertEqual(data.survey(world.encoder, world.chunk(0, 0).section_data, profiles, 63), FILL)
        world.set_block(0, 63, 0, blocks['water_cauldron'].state(level=3))
        self.assertEqual(data.survey(world.encoder, world.chunk(0, 0).section_data, profiles, 63), 0)


class PrecipitationPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server, self.clock = Server(), Clock()
        self.cold = self.server.create_instance('cold', PlatformGenerator(radius=24), biome='minecraft:snowy_plains')
        self.warm = self.server.create_instance('warm', PlatformGenerator(radius=24))
        self.weather = WeatherModule(auto=False, clock=self.clock)
        self.rules = GameRulesModule()
        self.weather_handle = self.server.install(self.weather)
        self.server.install(self.rules)
        self.surface = PrecipitationModule(self.weather, auto=False, clock=self.clock, random_source=Draws())
        self.server.install(self.surface)
        self.blocks = interaction_data().by_name

    async def asyncTearDown(self):
        await self.server.shutdown()
        self.assertFalse(self.surface.queue.slots or self.surface._records)

    async def test_freeze_in_clear_weather_and_fluid_header(self):
        world, data = self.cold, self.surface.data
        world.set_block(0, 63, 0, data.source_water, fluid=True)
        before = PacketReader(world.encoder.encode_chunk(world._read_blocks(0, 0)))
        # Unmodified section rows below the platform are shared empty records.
        si = (63 - world.encoder.min_y) // 16
        before.pos = si * len(world.encoder.empty_section)
        self.assertEqual((before.read_short(), before.read_short()), (256, 1))
        self.assertTrue(await self.surface.sample_column(world, 0, 0))
        self.assertEqual(world.get_block(0, 63, 0), data.ice)
        self.assertEqual(world.get_block(0, 64, 0), 0)
        after = PacketReader(world.encoder.encode_chunk(world._read_blocks(0, 0)))
        after.pos = si * len(world.encoder.empty_section)
        self.assertEqual((after.read_short(), after.read_short()), (256, 0))
        self.assertFalse(self.surface.queue.pending)

    async def test_open_edge_checks_tagged_water_and_roofs(self):
        world, data = self.cold, self.surface.data
        for x, z in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            world.set_block(x, 63, z, data.source_water, fluid=True)
        slab = self.blocks['oak_slab'].state(waterlogged=True)
        world.set_block(1, 63, 0, slab, fluid=True)
        self.assertFalse(await self.surface.sample_column(world, 0, 0))
        world.set_block(1, 63, 0, self.blocks['water'].state(level=2), fluid=True)
        self.assertFalse(await self.surface.sample_column(world, 0, 0))
        world.set_block(1, 63, 0, self.blocks['stone'].default)
        world.set_block(0, 70, 0, self.blocks['stone'].default)
        self.assertFalse(await self.surface.sample_column(world, 0, 0))
        world.set_block(0, 70, 0, 0)
        self.assertTrue(await self.surface.sample_column(world, 0, 0))

    async def test_snow_cap_snowy_dirt_and_ordinary_break(self):
        world, data = self.cold, self.surface.data
        grass = self.blocks['grass_block']
        world.set_block(0, 63, 0, grass.state(snowy=False))
        await self.rules.set(world, 'max_snow_accumulation_height', 3)
        await self.weather.set_weather(world, 'rain', immediate=True)
        for state in data.snow[:3]:
            self.assertTrue(await self.surface.sample_column(world, 0, 0))
            self.assertEqual(world.get_block(0, 64, 0), state)
        self.assertFalse(await self.surface.sample_column(world, 0, 0))
        self.assertEqual(world.get_block(0, 63, 0), grass.state(snowy=True))
        plan = BlockInteractionRules().break_block(world, (0, 64, 0))
        self.assertEqual(plan.changes, {(0, 64, 0): 0, (0, 63, 0): grass.state(snowy=False)})
        await self.rules.set(world, 'max_snow_accumulation_height', 0)
        self.assertFalse(await self.surface.sample_column(world, 1, 0))

    async def test_physical_block_light_stops_snow_and_freeze(self):
        world = self.cold
        self.server.install(LightingModule(world))
        await self.weather.set_weather(world, 'rain', immediate=True)
        world.set_block(1, 64, 0, self.blocks['light'].state(level=15))
        world.set_block(0, 63, 0, self.surface.data.source_water, fluid=True)
        self.assertFalse(await self.surface.sample_column(world, 0, 0))
        self.assertFalse(await self.surface.sample_column(world, 2, 0))
        world.set_block(1, 64, 0, 0)
        self.assertTrue(await self.surface.sample_column(world, 0, 0))
        self.assertTrue(await self.surface.sample_column(world, 2, 0))

    async def test_rain_query_honors_biome_roofs_and_provider_cleanup(self):
        for world in (self.warm, self.cold):
            await self.weather.set_weather(world, 'rain', immediate=True)
        self.assertTrue(self.surface.raining_at(self.warm, (0, 64, 0)))
        self.assertFalse(self.surface.raining_at(self.cold, (0, 64, 0)))
        self.warm.set_block(0, 66, 0, self.blocks['glass'].default)
        self.assertFalse(self.surface.raining_at(self.warm, (0, 64, 0)))
        self.assertTrue(self.surface.raining_at(self.warm, (0, 67, 0)))
        await self.weather_handle.aclose()
        self.assertFalse(hasattr(self.server, '_precipitation') or self.surface.queue.active)


class PrecipitationTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock, self.random = Clock(), Draws()
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, simulation_distance=1))
        self.world = self.server.create_instance('test', PlatformGenerator(radius=32), game_mode=0)
        self.server.default_instance = self.world
        self.weather = WeatherModule(auto=False, clock=self.clock)
        self.rules = GameRulesModule()
        self.entities = LivingEntitiesModule(auto_tick=False)
        for module in (self.weather, self.rules, self.entities):
            self.server.install(module)
        self.surface = PrecipitationModule(self.weather, entities=self.entities, auto=False,
                                           clock=self.clock, random_source=self.random)
        self.handle = self.server.install(self.surface)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await self.server.start()
        self.client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.blocks = interaction_data().by_name

    async def asyncTearDown(self):
        await self.client.close()
        await self.server.shutdown()
        self.assertFalse(self.surface.queue.pending or self.server._tasks)

    async def login(self):
        await self.client.configure('Precipitation')
        await self.client.load()
        await self.client.barrier()
        return next(iter(self.world.players))

    async def test_distance_change_reuses_known_cauldron_without_resending_chunks(self):
        pos = (32, 63, 0)
        self.world.set_block(*pos, self.blocks['cauldron'].default)
        await self.weather.set_weather(self.world, 'rain', immediate=True)
        player = await self.login()
        self.assertTrue(player.has_chunk(2, 0))
        self.assertNotIn(self.world, self.surface._schedules)
        await self.server.set_simulation_distance(2)
        self.assertEqual(self.surface._schedules[self.world].chunks, ((2, 0),))
        await self.server.set_simulation_distance(1)
        self.assertNotIn(self.world, self.surface.queue.pending)
        self.assertTrue(player.has_chunk(2, 0))

    async def test_scheduled_rain_fills_an_acknowledged_cauldron(self):
        world = self.world
        pos = (0, 63, 0)
        world.set_block(*pos, self.blocks['cauldron'].default)
        self.random.values = [0., .999999, 0.]
        await self.weather.set_weather(world, 'rain', immediate=True)
        await self.client.configure('Precipitation')
        await self.client.until('chunk_batch_finished')
        self.assertEqual(self.surface._records[(world, 0, 0)], FILL)
        self.assertFalse(self.surface.queue.pending)
        start = len(self.client.packets)
        await self.client.ack()
        await self.client.barrier()
        self.assertEqual(self.surface._schedules[world].chunks, ((0, 0),))
        self.clock.advance(.051)
        self.assertEqual(await self.surface.step(), 1)
        await self.client.barrier()
        fill = self.blocks['water_cauldron'].state(level=1)
        self.assertEqual(world.get_block(*pos), fill)
        self.assertEqual(parse_changes(self.client.packets[start:])[pos], fill)
        self.assertIsNone(self.surface.queue.error)

    async def test_biome_edit_arms_snow_and_rules_pause_it(self):
        world = self.world
        await self.login()
        await self.weather.set_weather(world, 'rain', immediate=True)
        self.assertFalse(self.surface._records or self.surface.queue.pending)
        snow = world.encoder.biome_ids['minecraft:snowy_plains']
        start = len(self.client.packets)
        self.assertTrue(await world.set_biome_live(0, 64, 0, snow))
        await self.client.until('chunk_biomes', start=start)
        self.assertIn(world, self.surface.queue.pending)
        await self.rules.set(world, 'random_tick_speed', 0)
        self.assertNotIn(world, self.surface.queue.pending)
        await self.rules.set(world, 'random_tick_speed', 7)
        self.assertEqual(self.surface._schedules[world].speed, 7)
        await self.rules.set(world, 'max_snow_accumulation_height', 0)
        self.assertNotIn(world, self.surface.queue.pending)

    async def test_new_candidate_while_first_batch_waits_for_ack(self):
        world = self.world
        await self.weather.set_weather(world, 'rain', immediate=True)
        await self.client.configure('Precipitation')
        await self.client.until('chunk_batch_finished')
        self.assertNotIn((world, 0, 0), self.surface._records)
        world.set_block(0, 63, 0, self.blocks['cauldron'].default)
        self.assertEqual(self.surface._records[(world, 0, 0)], FILL)
        self.assertNotIn(world, self.surface.queue.pending)
        await self.client.ack()
        await self.client.barrier()
        self.assertEqual(self.surface._schedules[world].chunks, ((0, 0),))

    async def test_accumulation_updates_block_and_lifts_player_and_entity(self):
        world = self.world
        player = await self.login()
        snow = world.encoder.biome_ids['minecraft:snowy_plains']
        world.set_biome(0, 64, 0, snow)
        await self.rules.set(world, 'max_snow_accumulation_height', 2)
        await self.weather.set_weather(world, 'rain', immediate=True)
        entity = self.entities.create(world, 'pig', (.5, 64., .5))
        count = len(self.client.packets)
        self.assertTrue(await self.surface.sample_column(world, 0, 0))
        self.assertTrue(await self.surface.sample_column(world, 0, 0))
        await self.client.until('position', start=count)
        await self.client.barrier()
        self.assertEqual((player.position[1], entity.position[1]), (64.125, 64.125))
        self.assertEqual(parse_changes(self.client.packets[count:])[(0, 64, 0)], self.surface.data.snow[1])
