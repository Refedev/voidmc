"""Deterministic positions, native block states and consistent snapshot edits."""

import unittest
from unittest.mock import patch

from mcserver import LandscapeGenerator, Server
from mcserver.interaction_data import interaction_data
from mcserver.world import surface_details


class SurfaceDetailTests(unittest.TestCase):
    def setUp(self):
        self.generator = LandscapeGenerator(42)
        self.world = Server().create_instance('terrain', self.generator)
        self.encoder = self.world.encoder

    def test_new_materials_and_log_axes_match_the_26_1_registry(self):
        materials = self.generator.materials
        data = interaction_data()
        native = {'andesite': 6, 'cobblestone': 14, 'mossy_cobblestone': 3368,
                  'granite': 2, 'diorite': 4, 'smooth_sandstone': 13481, 'moss_carpet': 27813,
                  'oak_log_x': 136, 'oak_log_z': 138, 'birch_log_x': 142, 'birch_log_z': 144,
                  'spruce_log_x': 139, 'spruce_log_z': 141, 'acacia_log_x': 148, 'acacia_log_z': 150}
        for name, state in native.items():
            with self.subTest(name=name):
                self.assertEqual(materials[name], state)
                block = data.block(state)
                if name.endswith(('_log_x', '_log_z')):
                    block_name, axis = name.rsplit('_', 1)
                    self.assertEqual(block.name, block_name)
                    self.assertEqual(block.properties(state), {'axis': axis})
                else:
                    self.assertEqual(block.name, name)

    def test_rocks_and_fallen_logs_cross_chunk_edges_in_world_coordinates(self):
        samples = {
            (-5, 64, -17): 'andesite', (-5, 66, -15): 'diorite',
            (106, 68, -209): 'spruce_log_z', (106, 68, -208): 'spruce_log_z',
            (164, 75, -144): 'spruce_log_z', (164, 75, -143): 'spruce_log_z',
            (164, 76, -143): 'snow', (164, 76, -146): 'spruce_log',
            (132, 70, 39): 'oak_log_x', (132, 71, 39): 'moss_carpet',
        }
        generator, encoder = self.generator, self.encoder
        keys = {(x // 16, z // 16) for x, y, z in samples}
        decoded = {}
        for key in sorted(keys, reverse=True):
            blocks = generator.generate(*key, encoder)
            decoded[key] = encoder.decode_chunk(encoder.encode_chunk(blocks))
        for (x, y, z), name in samples.items():
            with self.subTest(position=(x, y, z)):
                state = generator.materials[name]
                self.assertEqual(generator.get_block(x, y, z, encoder), state)
                self.assertEqual(decoded[x // 16, z // 16].get_block(x % 16, y, z % 16), state)
        # The terrain underneath the lowest log is solid, and the stump is separate.
        self.assertNotIn(generator.get_block(164, 74, -144, encoder), (0, generator.materials['water']))
        self.assertNotEqual(generator.get_block(164, 75, -145, encoder), generator.materials['spruce_log_z'])

    def test_generation_order_height_limits_and_sparse_reads_agree(self):
        encoder = self.encoder
        keys = ((-1, -2), (-1, -1), (10, -9), (10, -10), (8, 2), (2, -10))
        for sea in (encoder.min_y + 16, 62, encoder.min_y + encoder.height - 33):
            forward, reverse = (LandscapeGenerator(42, sea_level=sea) for _ in range(2))
            payload = {}
            for key in keys:
                payload[key] = encoder.encode_chunk(forward.generate(*key, encoder))
            for cx, cz in reversed(keys):
                chunk = reverse.generate(cx, cz, encoder)
                self.assertEqual(payload[cx, cz], encoder.encode_chunk(chunk))
                for z in range(16):
                    for x in range(16):
                        wx, wz = cx * 16 + x, cz * 16 + z
                        ground = forward.height_at(wx, wz)
                        for y in range(ground + 1, min(ground + 6, encoder.min_y + encoder.height)):
                            self.assertEqual(forward.get_block(wx, y, wz, encoder), chunk.get_block(x, y, z),
                                             (sea, wx, y, wz))

    def test_disable_details_preserves_biomes_water_except_reef_rock_and_standing_trunks(self):
        encoder = self.encoder
        generator = LandscapeGenerator(42, surface_details=False)
        reefs = {state for name, state in generator.materials.items() if name.endswith('_coral_block')}
        trunks = {generator.materials[tree + '_log'] for tree in ('oak', 'birch', 'spruce', 'acacia')}
        for cx, cz in ((-1, -2), (-1, -1), (10, -9), (10, -10), (8, 2), (2, -10)):
            original = generator.generate(cx, cz, encoder)
            decorated = self.generator.generate(cx, cz, encoder)
            self.assertEqual(original.biomes, decorated.biomes)
            for i in range(encoder.section_count):
                old, new = original._sections.get(i), decorated._sections.get(i)
                displaced = sum(count for state, count in zip(new.palette, new.counts)
                                if (state >> 1) in reefs) if new else 0
                self.assertEqual(old.fluids if old else 0, (new.fluids if new else 0) + displaced)
            for z in range(16):
                for x in range(16):
                    ground = generator.height_at(cx * 16 + x, cz * 16 + z)
                    for y in range(max(encoder.min_y, ground - 3), ground + 1):
                        self.assertEqual(original.get_block(x, y, z), decorated.get_block(x, y, z))
                    for y in range(ground + 1, ground + 9):
                        old = original.get_block(x, y, z)
                        if old in trunks:
                            self.assertEqual(decorated.get_block(x, y, z), old)
        self.assertEqual(generator.get_block(-5, 66, -15, encoder), 0)
        self.assertIsNone(generator._detail_cell)

    def test_cached_cell_and_spawn_share_geometry_without_materializing_chunks(self):
        generator, world = self.generator, self.world
        with patch.object(surface_details, 'plan', wraps=surface_details.plan) as plan:
            with patch.object(LandscapeGenerator, 'generate', side_effect=AssertionError('unexpected chunk')):
                state = world.get_block(-5, 66, -15)
                self.assertEqual(state, generator.materials['diorite'])
                self.assertEqual(generator.spawn(-5, -15), (-4.5, 68.0, -14.5))
                self.assertEqual(plan.call_count, 1)
                world.get_block(132, 70, 39)
                self.assertEqual(plan.call_count, 2)
                generator.seed = 41
                self.assertIsNone(generator._detail_cell)
                generator._surface_detail(-1, -1)
                self.assertEqual(plan.call_count, 3)
                generator.sea_level = 63
                self.assertIsNone(generator._detail_cell)
        self.assertFalse(world.cache)
        self.assertFalse(world.modified_chunk_count)
