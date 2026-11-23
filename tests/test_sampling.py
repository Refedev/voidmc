"""Sparse reads must agree with generated snapshots and preserve cache ownership."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from mcserver import Server, ChunkBlocks, PlatformGenerator, LandscapeGenerator
from mcserver.world.encoding import ChunkEncoder


class SamplingTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.instance = self.server.create_instance('sampling')
        self.encoder = self.instance.encoder

    def test_landscape_sampler_matches_surface_decor_and_chunk_seams(self):
        found = set()
        for seed in (42, 103):
            generator = LandscapeGenerator(seed)
            for cx, cz in ((0, 0), (-1, 0), (1, 0), (0, -5), (-3, -2), (2, 4)):
                chunk = generator.generate(cx, cz, self.encoder)
                for z in range(16):
                    for x in range(16):
                        wx, wz = cx*16+x, cz*16+z
                        height = generator.height_at(wx, wz)
                        for y in {-64, -63, 319, generator.sea_level, *range(height-4, height+9)}:
                            expected = chunk.get_block(x, y, z)
                            self.assertEqual(generator.get_block(wx, y, wz, self.encoder), expected,
                                             (seed, wx, y, wz))
                            found.add(expected)
        materials = LandscapeGenerator().materials
        for name in ('water', 'short_grass', 'poppy', 'dandelion'):
            self.assertIn(materials[name], found)
        for part in ('log', 'leaves'):
            self.assertTrue(any(materials[f'{tree}_{part}'] in found
                                for tree in ('oak', 'birch', 'spruce', 'acacia')), part)

    def test_samplers_respect_nondefault_dimension_and_negative_platform_edges(self):
        encoder = self.server.create_instance('end', dimension='minecraft:the_end').encoder
        generator = LandscapeGenerator(17, sea_level=32)
        for cx, cz in ((-1, -1), (0, 0)):
            chunk = generator.generate(cx, cz, encoder)
            for x in (0, 1, 15):
                for z in (0, 8, 15):
                    for y in range(encoder.min_y, encoder.min_y+encoder.height):
                        self.assertEqual(generator.get_block(cx*16+x, y, cz*16+z, encoder),
                                         chunk.get_block(x, y, z))
        generator = PlatformGenerator(radius=17, y=0)
        for cx in (-2, -1, 0, 1):
            chunk = generator.generate(cx, 0, encoder)
            for x in range(16):
                for y in (0, 1):
                    self.assertEqual(generator.get_block(cx*16+x, y, 0, encoder),
                                     chunk.get_block(x, y, 0) if chunk else 0)

    def test_native_read_encodes_lazily_and_owns_snapshot(self):
        template = ChunkBlocks()
        template.set_block(0, 0, 0, 1)
        self.instance.generator = SimpleNamespace(generate=lambda *args: template)
        with patch.object(ChunkEncoder, 'encode_chunk', wraps=self.encoder.encode_chunk) as encode:
            self.assertEqual(self.instance.get_block(0, 0, 0), 1)
            self.assertEqual(encode.call_count, 0)
            template.set_block(0, 0, 0, 2)
            self.assertEqual(self.instance.get_block(0, 0, 0), 1)
            data = self.instance.chunk(0, 0).section_data
            self.assertEqual(encode.call_count, 1)
            self.assertEqual(self.encoder.decode_chunk(data).get_block(0, 0, 0), 1)
            self.assertEqual(self.instance.chunk(0, 0).section_data, data)
            self.assertEqual(encode.call_count, 1)
        self.instance.invalidate()
        self.assertEqual(self.instance.get_block(0, 0, 0), 2)

    def test_sparse_reads_do_not_allocate_chunks_and_modified_snapshot_wins(self):
        generator = PlatformGenerator(radius=32)
        self.instance.generator = generator
        with patch.object(PlatformGenerator, 'generate', wraps=generator.generate) as generate:
            for x in range(-32, 33):
                self.assertEqual(self.instance.get_block(x, 63, 0), 1)
            self.assertEqual(generate.call_count, 0)
            self.assertEqual(len(self.instance.cache), 0)
            self.instance.set_blocks([(0, 63, 0, 2, False), (0, 64, 0, 1, False)])
            self.assertEqual(generate.call_count, 1)
        generator.y = 62
        self.instance.invalidate()
        self.assertEqual(self.instance.get_block(0, 63, 0), 2)
        self.assertEqual(self.instance.get_block(0, 62, 0), 0)
        self.instance.reset_blocks()
        self.assertEqual(self.instance.get_block(0, 62, 0), 1)

    def test_legacy_decode_is_cached_and_native_reads_obey_budget(self):
        data = self.encoder.encode_blocks([(0, 0, 0, 1)])
        self.instance.generator = SimpleNamespace(generate=lambda *args: data)
        with patch.object(ChunkEncoder, 'decode_chunk', wraps=self.encoder.decode_chunk) as decode:
            for _ in range(10):
                self.assertEqual(self.instance.get_block(0, 0, 0), 1)
            self.assertEqual(decode.call_count, 1)
        self.instance.invalidate()
        self.instance.cache.max_bytes = 1
        self.assertEqual(self.instance.get_block(0, 0, 0), 1)
        self.assertEqual(len(self.instance.cache), 0)
        self.assertEqual(self.instance.cache.bytes_used, 0)


if __name__ == '__main__':
    unittest.main()
