"""Terrain contracts: quart biomes, bounded sparse reads and world seams."""
import copy
import unittest
from unittest.mock import patch

from mcserver import LandscapeGenerator, Server
from mcserver.interaction_data import interaction_data


BIOME_FIXTURES = {
    'badlands': (-2048, -2048), 'desert': (960, -2048), 'beach': (-1984, -2048),
    'jungle': (-1856, -2048), 'cherry_grove': (-1600, -2048),
    'forest': (-704, -1984), 'taiga': (-1536, -2048),
    'snowy_plains': (-1408, -2048), 'cold_ocean': (-1152, -2048), 'ocean': (-256, -2048),
    'birch_forest': (192, -1984), 'swamp': (-384, -2048),
    'dark_forest': (-1664, -2048), 'warm_ocean': (-832, -2048),
    'mushroom_fields': (-1088, -2048), 'meadow': (1024, -2048),
    'flower_forest': (640, -1856), 'river': (-576, -2048), 'savanna': (-48, 16),
    'plains': (256, -2048), 'stony_peaks': (-1536, -1984),
}


class DecoratedTerrainTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.generator = LandscapeGenerator(42)
        self.world = self.server.create_instance('terrain', self.generator)
        self.encoder = self.world.encoder

    def test_lattice_grid_matches_scalar_samples_at_negative_and_large_coordinates(self):
        g = self.generator
        for cx, cz in ((0, 0), (-1, -1), (-33, 17), (167772, -167773)):
            for scale, salt in ((16, 2), (64, 1), (128, 104), (256, 105), (512, 101)):
                with self.subTest(chunk=(cx, cz), scale=scale):
                    expected = [g._noise(cx * 16 + x, cz * 16 + z, scale, salt)
                                for z in range(16) for x in range(16)]
                    self.assertEqual(g._grid(cx, cz, scale, salt), expected)

    def test_lattice_layer_reuses_four_corner_hashes(self):
        calls = []
        original = LandscapeGenerator._hash

        def record(generator, x, z, salt=0):
            calls.append((x, z, salt))
            return original(generator, x, z, salt)

        with patch.object(LandscapeGenerator, '_hash', record):
            self.assertEqual(len(self.generator._grid(-3, 5, 256, 105)), 256)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(set(calls)), 4)

    def test_bulk_palette_packing_preserves_every_index_at_each_width(self):
        from mcserver.world.blocks import BlockSection
        import random
        rng = random.Random(190)
        for size in (2, 4, 9, 16, 17, 201):
            palette = tuple(range(100,100+size))
            indices = bytes(rng.randrange(size) for _ in range(4096))
            section = BlockSection.from_palette(palette,indices,(100,))
            expected = [(palette[i]<<1) | (i==0) for i in indices]
            self.assertEqual([section.value(i) for i in range(4096)],expected)

    def test_all_biomes_are_reachable_and_wire_cells_match_sampler(self):
        g, e = self.generator, self.encoder
        for name, (x, z) in BIOME_FIXTURES.items():
            with self.subTest(biome=name):
                self.assertEqual(g.biome_at(x, z), name)
                native = g.generate(x // 16, z // 16, e)
                decoded = e.decode_chunk(e.encode_chunk(native))
                for lx in (0, 3, 4, 15):
                    for lz in (0, 3, 4, 15):
                        wx, wz = x // 16 * 16 + lx, z // 16 * 16 + lz
                        expected_name = g.biome_at(wx // 4 * 4 + 2, wz // 4 * 4 + 2)
                        expected = e.biome_ids['minecraft:' + expected_name]
                        for y in (e.min_y, -1, 63, 80, e.min_y + e.height - 1):
                            self.assertEqual(native.get_biome(lx, y, lz), expected)
                            self.assertEqual(decoded.get_biome(lx, y, lz, e.biome_id), expected)
                            self.assertEqual(g.get_biome(wx, y, wz, e), expected)

    def test_sampler_matches_columns_in_each_biome_and_both_sea_level_extremes(self):
        for sea_level in (self.encoder.min_y + 16,
                          self.encoder.min_y + self.encoder.height - 33):
            generator = LandscapeGenerator(42, sea_level=sea_level)
            for x, z in BIOME_FIXTURES.values():
                native = generator.generate(x // 16, z // 16, self.encoder)
                for lx in (0, 5, 10, 15):
                    for lz in (0, 5, 10, 15):
                        wx, wz = x // 16 * 16 + lx, z // 16 * 16 + lz
                        surface = generator.height_at(wx, wz)
                        for y in range(max(self.encoder.min_y, surface - 5),
                                       min(surface + 13, self.encoder.min_y + self.encoder.height)):
                            self.assertEqual(generator.get_block(wx, y, wz, self.encoder),
                                             native.get_block(lx, y, lz), (sea_level, wx, y, wz))

    def test_terrain_states_use_real_native_properties_and_shared_immutable_materials(self):
        g = self.generator
        data = interaction_data()
        other = LandscapeGenerator(7)
        self.assertIs(g.materials, other.materials)
        self.assertEqual(len(g.materials), len(set(g.materials.values())))
        for tree in ('oak', 'birch', 'spruce', 'acacia'):
            state = g.materials[tree + '_leaves']
            self.assertEqual(data.block(state).name, tree + '_leaves')
            self.assertEqual(data.properties(state),
                             {'distance': 7, 'persistent': True, 'waterlogged': False})
        self.assertTrue(data.properties(g.materials['snowy_grass_block'])['snowy'])
        for plant in ('short_dry_grass', 'tall_dry_grass'):
            self.assertEqual(data.block(g.materials[plant]).name, plant)
        with self.assertRaises(TypeError):
            g.materials['air'] = 1

    def test_bent_acacia_crosses_negative_chunk_seam_with_matching_sparse_reads(self):
        g, e = self.generator, self.encoder
        x, z = -31, 9
        self.assertEqual(g.biome_at(x, z), 'savanna')
        tree, = (row for row in g._trees(x, x, z, z) if row[:2] == (x, z))
        _, _, ground, species, (trunk, _), _nest = tree
        self.assertEqual((species, trunk[-1]), ('acacia', (-2, 0)))
        y = ground + len(trunk)
        left, right = g.generate(-3, 0, e), g.generate(-2, 0, e)
        self.assertEqual(left.get_block(15, y, z), g.materials['acacia_log'])
        self.assertEqual(right.get_block(0, y, z), g.materials['acacia_leaves'])
        counts = set()
        for wx in range(-48, -16):
            generated = left if wx < -32 else right
            for wz in range(16):
                surface = g.height_at(wx, wz)
                for wy in range(surface+1, surface+12):
                    state = generated.get_block(wx%16, wy, wz%16)
                    self.assertEqual(state, g.get_block(wx, wy, wz, e), (wx, wy, wz))
                    counts.add(state)
        self.assertTrue({g.materials['acacia_log'], g.materials['acacia_leaves'],
                         g.materials['short_dry_grass'], g.materials['tall_dry_grass']} <= counts)

    def test_sparse_sample_cache_is_lazy_bounded_and_can_be_disabled(self):
        g = LandscapeGenerator(42, sample_cache_bytes=1024, sample_cache_entries=3)
        self.assertIsNone(g._samples)
        self.assertEqual(g.get_block(0, -64, 0, self.encoder), g.materials['bedrock'])
        self.assertIsNone(g._samples)
        # The next layer now blends bedrock with deepslate.
        self.assertEqual(g.get_block(0, -63, 0, self.encoder), g.materials['bedrock'])
        self.assertEqual(g.get_block(1, -63, 0, self.encoder), g.geology['deepslate'])
        self.world.generator = g
        with patch.object(LandscapeGenerator, 'generate', side_effect=AssertionError('unnecessary chunk')):
            for i in range(100):
                self.world.get_block(i * 17, 68, -i * 31)
                self.world.get_biome(i * 17, 68, -i * 31)
        self.assertLessEqual(len(g._samples), 3)
        self.assertLessEqual(g._samples.bytes_used, 1024)
        self.assertFalse(self.world.cache)
        self.assertEqual(self.world.modified_chunk_count, 0)
        disabled = LandscapeGenerator(sample_cache_bytes=0)
        disabled.biome_at(0, 0)
        self.assertIsNone(disabled._samples)

    def test_configuration_changes_drop_sparse_cache_and_retain_edited_world(self):
        g = self.generator
        x, z = -1408, -2048
        old = self.world.chunk(x // 16, z // 16).section_data
        self.world.set_block(x, 100, z, g.materials['stone'])
        g.biome_at(x, z)
        g.seed = 9876
        self.assertIsNone(g._samples)
        self.assertEqual(g._column(x, z), LandscapeGenerator(9876)._column(x, z))
        g.sea_level = 70
        self.assertIsNone(g._samples)
        self.assertEqual(g._column(x, z), LandscapeGenerator(9876, 70)._column(x, z))
        self.world.invalidate()
        self.assertEqual(self.world.get_block(x, 100, z), g.materials['stone'])
        self.world.reset_blocks()
        self.assertNotEqual(self.world.chunk(x // 16, z // 16).section_data, old)
        for name in ('seed', 'sea_level'):
            with self.assertRaises(ValueError):
                setattr(g, name, True)

    def test_whole_column_biomes_are_shared_in_chunk_copies_and_edits_preserve_them(self):
        native = self.generator.generate(-40, -128, self.encoder)
        # Make a controlled uniform section even when every layer contains veins.
        native.fill_section(2, self.generator.geology['deepslate'])
        clone = copy.deepcopy(native)
        self.assertIs(clone.biomes, native.biomes)
        before = native.get_biome(0, 64, 0)
        clone.set_block(0, 64, 0, 1)
        self.assertEqual(clone.get_biome(0, 64, 0), before)
        native.set_biome(0, 64, 0, self.encoder.biome_id)
        self.assertEqual(clone.get_biome(0, 64, 0), before)
        # Underground sections without veins stay scalar; sky stays implicit.
        self.assertEqual(clone._sections[2].bits, 0)
        self.assertEqual(clone.get_block(2, -30, 2), self.generator.geology['deepslate'])
        self.assertTrue(all(si < 12 for si in clone._sections))

    def test_ore_faces_and_interiors_match_direct_queries_and_wire(self):
        generator, encoder = self.generator, self.encoder
        ore_ids = {value for name, value in generator.geology.items() if name.endswith('_ore')}
        found = set()
        crosses = False
        for cx in range(-3, 4):
            chunk = generator.generate(cx, -1, encoder)
            wire = encoder.decode_chunk(encoder.encode_chunk(chunk))
            for y in range(encoder.min_y, generator.sea_level - 14):
                for x in (0, 3, 8, 12, 15):
                    for z in range(16):
                        value = chunk.get_block(x, y, z)
                        wx, wz = cx*16+x, z-16
                        self.assertEqual(value, generator.get_block(wx, y, wz, encoder), (wx, y, wz))
                        self.assertEqual(value, wire.get_block(x, y, z))
                        if value in ore_ids:
                            found.add(value)
                            if x == 15 and generator.get_block(wx+1, y, wz, encoder) == value:
                                crosses = True
        self.assertGreaterEqual(len(found), 4)
        self.assertTrue(crosses)
