from collections import deque
import json
from pathlib import Path
import random
import unittest
from types import SimpleNamespace

from mcserver import ChunkBlocks, LandscapeGenerator, PlatformGenerator, Server
from mcserver.modules.lighting import LightingModule
from mcserver.world.blocks import BlockSection
from mcserver.world.lighting import LightEngine, PLANE, WIDTH
from light_helpers import heightmaps, level, light_layers
from test_lighting_data import state


class LightPropagationTests(unittest.TestCase):
    @staticmethod
    def reference(data, properties, shapes, sky):
        # Scalar relaxation over the entire halo, including its outer faces.
        # Introduce sky at the top only. Do not use the solver's direct pass,
        # seed masks, distance pruning or packed buffers.
        light = bytearray(value >> 4 if not sky else 0 for value in properties)
        if sky:
            for i in range(len(light) - PLANE, len(light)):
                if not data.occludes(0, shapes[i], 0):
                    light[i] = 15 - (properties[i] & 15)
        pending = deque(i for i, value in enumerate(light) if value > 1)
        while pending:
            i = pending.popleft()
            y, column = divmod(i, PLANE)
            z, x = divmod(column, WIDTH)
            for direction, (dx, dy, dz) in enumerate(((0,-1,0), (0,1,0), (0,0,-1),
                                                        (0,0,1), (-1,0,0), (1,0,0))):
                if not (0 <= x + dx < WIDTH and 0 <= z + dz < WIDTH):
                    continue
                j = (y + dy) * PLANE + (z + dz) * WIDTH + x + dx
                if not 0 <= j < len(light):
                    continue
                damp = properties[j] & 15
                value = light[i] - (damp or 1)
                if sky and dy == -1 and light[i] == 15 and not damp:
                    value = 15
                if value > light[j] and not data.occludes(shapes[i], shapes[j], direction):
                    light[j] = value
                    if value > 1:
                        pending.append(j)
        return light

    def test_center_matches_full_halo_with_dense_sources_and_blocked_sky(self):
        from mcserver.world.light_data import light_data
        data = light_data()
        engine = LightEngine(data)
        rng = random.Random(775)
        size = PLANE * 5
        for shaped in (False, True):
            shapes = bytearray(size)
            if shaped:
                patterns = len(data.patterns) // 6
                for i in range(1, size, 5):
                    shapes[i] = rng.randrange(patterns)
            properties = bytearray(rng.choice((0, 0, 0, 1, 2, 15, 0xf0, 0x70)) for _ in range(size))
            for sky in (False, True):
                with self.subTest(shaped=shaped, sky=sky):
                    expected = self.reference(data, properties, shapes, sky)
                    faces = shapes if shaped else None
                    actual = (engine._direct_sky_sync(properties, faces, 15) if sky
                              else bytearray(value >> 4 for value in properties))
                    engine._flood_sync(actual, properties, faces, sky=sky)
                    for y in range(5):
                        for z in range(16, 32):
                            start = y * PLANE + z * WIDTH + 16
                            self.assertEqual(actual[start:start + 16], expected[start:start + 16])

    def test_dense_emission_seeds_only_the_exposed_faces(self):
        # An enclosed lava volume cannot light an adjacent cell more brightly.
        sources = bytearray([15]) * (3 * PLANE)
        _, queue = LightEngine._seed_queue(sources, bytearray(len(sources)), False)
        self.assertFalse(queue)
        middle = PLANE + 23 * WIDTH + 23
        sources[middle] = 0
        _, queue = LightEngine._seed_queue(sources, bytearray(len(sources)), False)
        self.assertCountEqual(queue, [middle + d for d in (-1, 1, -WIDTH, WIDTH, -PLANE, PLANE)])

    def test_only_light_that_can_reach_the_center_crosses_the_halo(self):
        from mcserver.world.light_data import light_data
        engine = LightEngine(light_data())
        for dx, dz, expected in ((-14, 0, 1), (-15, 0, 0), (-8, -6, 1), (-8, -7, 0)):
            center = 16 * WIDTH + 16
            light = bytearray(PLANE)
            light[center + dx + dz * WIDTH] = 15
            engine._flood_sync(light, bytearray(PLANE), None)
            self.assertEqual(light[center], expected)


class LightEngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('world')
        self.module = LightingModule(self.world)
        self.handle = self.server.install(self.module)

    async def asyncTearDown(self):
        await self.handle.aclose()
        self.assertIsNone(self.world.lighting)
        self.assertFalse(self.module._pending)
        self.assertFalse(self.module._instances)
        self.assertIsNone(self.module._worker)

    async def lights(self, cx=0, cz=0):
        packet = await self.world.chunk_async(cx, cz)
        return packet, light_layers(packet.light_data, self.world.encoder.height)

    async def test_empty_world_full_sun_including_boundary_sections_and_zero_heightmaps(self):
        packet, (sky, block) = await self.lights()
        self.assertTrue(all(row == b'\xff'*2048 for row in sky))
        self.assertEqual(block, [None]*26)
        self.assertEqual(heightmaps(packet.heightmaps), {1: [0]*256, 4: [0]*256, 5: [0]*256})
        self.assertEqual(packet.section_data, self.world.encoder.empty_data)
        self.assertIs(packet.light_data, self.world.encoder.light_data)

    async def test_async_section_encoder_preserves_compact_and_global_wire_bytes(self):
        native = ChunkBlocks()
        for si, count in enumerate((2, 17, 65, 256)):
            native.set_section(si, tuple(range(count)), bytes(index % count for index in range(4096)))
        global_section = BlockSection()
        for index in range(257):
            global_section.set(index, 1000 + index)
        native._sections[4] = global_section
        pauses = 0

        async def pause():
            nonlocal pauses
            pauses += 1

        encoder = self.world.encoder
        actual = await encoder.encode_chunk_async(native, SimpleNamespace(pause=pause))
        self.assertEqual(actual, encoder.encode_chunk(native))
        self.assertEqual(pauses, encoder.section_count)

    async def test_suspended_platform_shadow_continues_below_the_roof_band(self):
        self.world.generator = PlatformGenerator(radius=4, y=63)
        packet, (sky, block) = await self.lights()
        for y in (-80, -64, 0, 47, 62):
            self.assertEqual(level(sky, 0, y, 0), 10, y)
        self.assertEqual(level(sky, 0, 63, 0), 0)
        self.assertEqual(level(sky, 0, 64, 0), 15)
        self.assertEqual(level(sky, 5, 62, 0), 15)
        maps = heightmaps(packet.heightmaps)
        for values in maps.values():
            self.assertEqual(values[0], 128)
            self.assertEqual(values[5], 0)

    async def test_torch_gradient_and_top_boundary(self):
        torch = state('torch')
        self.world.set_block(0, 319, 0, torch)
        packet, (sky, block) = await self.lights()
        self.assertEqual(level(block, 0, 319, 0), 14)
        self.assertEqual(level(block, 1, 319, 0), 13)
        self.assertEqual(level(block, 0, 320, 0), 13)
        self.assertEqual(level(block, 13, 319, 0), 1)
        self.assertEqual(level(block, 14, 319, 0), 0)
        self.assertEqual(level(sky, 0, 319, 0), 15)
        maps = heightmaps(packet.heightmaps)
        self.assertEqual(maps[1][0], 384)
        self.assertEqual(maps[4][0], 0)

    async def test_halo_light_across_negative_seam_and_invalidation_on_remove(self):
        self.world.set_block(-1, 64, 0, state('torch'))
        _, (_, block) = await self.lights()
        self.assertEqual(level(block, 0, 64, 0), 13)
        self.assertTrue(self.module.cache)
        self.world.set_block(-1, 64, 0, 0)
        self.assertFalse(self.module.cache)
        _, (_, block) = await self.lights()
        self.assertTrue(all(row is None for row in block))

    async def test_native_water_column_dampening_and_fluid_count_survive(self):
        water = state('water', level=0)

        def generate(cx, cz, encoder):
            chunk = ChunkBlocks(encoder.min_y, encoder.height)
            chunk.fill_section((64-encoder.min_y)//16, water, fluid=True)
            return chunk

        self.world.generator = SimpleNamespace(generate=generate)
        packet, (sky, _) = await self.lights()
        for y, expected in ((80, 15), (79, 14), (78, 13), (66, 1), (65, 0), (40, 0)):
            self.assertEqual(level(sky, 8, y, 8), expected, y)
        decoded = self.world.encoder.decode_chunk(packet.section_data)
        self.assertEqual(decoded._unknown_fluids[(64+64)//16], 4096)
        self.assertEqual(heightmaps(packet.heightmaps)[4][0], 144)

    async def test_world_surface_motion_and_no_leaves_use_separate_native_predicates(self):
        self.world.set_block(0, 63, 0, state('stone'))
        self.world.set_block(0, 70, 0, state('oak_leaves', distance=7, persistent=True, waterlogged=False))
        self.world.set_block(0, 75, 0, state('torch'))
        packet, _ = await self.lights()
        maps = heightmaps(packet.heightmaps)
        self.assertEqual((maps[1][0], maps[4][0], maps[5][0]), (140, 135, 128))

    async def test_bottom_slab_blocks_downward_light_but_top_slab_blocks_entry(self):
        # Enclosed3x3 shaft prevents an alternate air path around the slab.
        stone = state('stone')
        for y in range(60, 68):
            for x in (-1, 0, 1):
                for z in (-1, 0, 1):
                    if x or z or y in (60, 67):
                        self.world.set_block(x, y, z, stone)
        self.world.set_block(0, 65, 0, state('torch'))
        self.world.set_block(0, 64, 0, state('stone_slab', type='bottom', waterlogged=False))
        _, (_, block) = await self.lights()
        self.assertEqual(level(block, 0, 64, 0), 13)
        self.assertEqual(level(block, 0, 63, 0), 0)
        self.world.set_block(0, 64, 0, state('stone_slab', type='top', waterlogged=False))
        _, (_, block) = await self.lights()
        self.assertEqual(level(block, 0, 64, 0), 0)
        self.assertEqual(level(block, 0, 63, 0), 0)

    async def test_non_skylight_dimension_remains_dark_except_local_emitters(self):
        world = self.server.create_instance('nether', dimension='minecraft:the_nether')
        self.module.attach(world)
        self.assertFalse(world.encoder.has_skylight)
        self.assertTrue(all(row is None for row in light_layers(world.encoder.light_data, world.encoder.height)[0]))
        world.set_block(0, 64, 0, state('redstone_torch', lit=True))
        packet = await world.chunk_async(0, 0)
        sky, block = light_layers(packet.light_data, world.encoder.height)
        self.assertTrue(all(row is None for row in sky))
        self.assertEqual(level(block, 0, 64, 0, min_y=world.encoder.min_y), 7)
        self.assertEqual(level(block, 1, 64, 0, min_y=world.encoder.min_y), 6)

    async def test_landscape_underground_is_dark_and_surface_is_sunlit(self):
        self.world.generator = LandscapeGenerator(42)
        _, (sky, _) = await self.lights()
        for x, z in ((0, 0), (7, 11), (15, 15)):
            surface = self.world.generator.height_at(x, z)
            self.assertEqual(level(sky, x, surface-6, z), 0)
            self.assertEqual(level(sky, x, 120, z), 15)

    async def test_end_uses_target_registry_skylight_instead_of_an_old_dimension_assumption(self):
        world = self.server.create_instance('end', dimension='minecraft:the_end')
        self.module.attach(world)
        self.assertTrue(world.encoder.has_skylight)
        packet = await world.chunk_async(0, 0)
        sky, _ = light_layers(packet.light_data, world.encoder.height)
        self.assertTrue(all(row == b'\xff'*2048 for row in sky))

    async def test_random_enclosed_volume_matches_independent_voxel_reference(self):
        reference = json.loads((Path(__file__).parent / 'data/lighting_reference.json').read_text(encoding='utf-8'))
        rows = {row['id']: row for row in reference['fixtures']}
        stone, torch, glowstone = (state(name) for name in ('stone', 'torch', 'glowstone'))
        choices = (0, 0, state('glass'), state('water', level=0), stone,
                   state('stone_slab', type='bottom', waterlogged=False),
                   state('oak_stairs', facing='east', half='bottom', shape='straight', waterlogged=False))
        rng = random.Random(92)
        cells = {(x, y, z): rng.choice(choices) for x in range(4, 13)
                 for y in range(60, 69) for z in range(4, 13)}
        cells[(8, 64, 8)], cells[(5, 61, 5)] = torch, glowstone

        def generate(cx, cz, encoder):
            chunk = ChunkBlocks(encoder.min_y, encoder.height)
            for si in range(encoder.section_count):
                chunk.fill_section(si, stone)
            if (cx, cz) == (0, 0):
                for position, block in cells.items():
                    chunk.set_block(*position, block)
            return chunk

        self.world.generator = SimpleNamespace(generate=generate)
        _, (_, actual) = await self.lights()
        expected = {position: rows[block]['emission'] for position, block in cells.items()}
        queue = deque(position for position, light in expected.items() if light)
        directions = ((0,-1,0),(0,1,0),(0,0,-1),(0,0,1),(-1,0,0),(1,0,0))
        while queue:
            source = queue.popleft()
            for direction, delta in enumerate(directions):
                target = tuple(a+b for a, b in zip(source, delta))
                if target not in cells:
                    continue
                candidate = expected[source] - max(1, rows[cells[target]]['dampening'])
                if candidate <= expected[target]:
                    continue
                face_a = rows[cells[source]]['faces'][direction]
                face_b = rows[cells[target]]['faces'][direction ^ 1]
                bit = face_a * self.module.data.face_count + face_b
                if self.module.data.occlusion[bit // 8] >> (bit % 8) & 1:
                    continue
                expected[target] = candidate
                queue.append(target)
        for (x, y, z), wanted in expected.items():
            self.assertEqual(level(actual, x, y, z), wanted, (x, y, z))
