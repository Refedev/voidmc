"""Worker cache lifetime, import isolation and template packing regressions."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import unittest

from mcserver import Server, ServerConfig, LandscapeGenerator
from mcserver.workers import _interp_context, _interp_light, generator_spec
from mcserver.world.blocks import ChunkBlocks, MAX_STATE
from mcserver.world.structure_blocks import StructureBlocks
from tests.worker_probe import _inspect_worker


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_core_disables_all_pools_even_with_preset_counts(self):
        from mcserver.__main__ import _resolve_app_config
        from mcserver import PlatformGenerator
        server = Server(_resolve_app_config(['--cores', '1']).server)
        self.addAsyncCleanup(server.shutdown)
        workers = server.workers
        self.assertEqual(workers.layout.chunk_backend, 'inline')
        self.assertFalse(workers.chunk_enabled or workers.network_enabled or workers.physics_enabled)
        world = server.create_instance('single', PlatformGenerator())
        spec = generator_spec(world)
        raw = await workers.build_raw_chunks(spec, [(0, 0)])
        lit = await workers.build_lit_chunks(spec, [(0, 0)])
        self.assertEqual(raw[0][2], world.chunk(0, 0).section_data)
        self.assertEqual(lit[0][2], raw[0][2])
        self.assertFalse(any(workers.active_pools.values()))

    async def test_concurrent_edit_replaces_earlier_cache_hit_in_mixed_batch(self):
        from unittest.mock import patch
        from mcserver import PlatformGenerator
        from mcserver.modules.lighting import LightingModule
        from mcserver.workers import ServerWorkers
        for lit in (False, True):
            with self.subTest(lighting=lit):
                server = Server(ServerConfig(chunk_workers=1))
                self.addAsyncCleanup(server.shutdown)
                world = server.create_instance('mixed', PlatformGenerator())
                if lit:
                    server.install(LightingModule(world))
                first = await world.chunk_async(0, 0)
                method = 'build_lit_chunks' if lit else 'build_raw_chunks'
                build = getattr(ServerWorkers, method)

                async def edit_while_building(workers, spec, coords, **kwargs):
                    self.assertEqual(coords, [(4, 0)])
                    self.assertTrue(world.set_block(0, 75, 0, 1))
                    return await build(workers, spec, coords, **kwargs)

                with patch.object(ServerWorkers, method, edit_while_building):
                    packets = await world.chunks_async([(0, 0), (4, 0), (0, 0)])
                self.assertNotEqual(first.section_data, packets[0].section_data)
                self.assertEqual(packets[2].section_data, packets[0].section_data)
                data = world.encoder.decode_chunk(packets[0].section_data)
                self.assertEqual(data.get_block(0, 75, 0), 1)
                self.assertEqual(packets[1].section_data, world.encoder.empty_data)

    async def test_interpreter_reuses_halo_across_calls_and_separates_seeds(self):
        server = Server(ServerConfig(chunk_workers=1))
        self.addAsyncCleanup(server.shutdown)
        workers = server.workers
        if workers.layout.chunk_backend != 'subinterpreters':
            self.skipTest('Requires isolated Python interpreters')
        first = generator_spec(server.create_instance('one', LandscapeGenerator(42)))
        second = generator_spec(server.create_instance('two', LandscapeGenerator(43)))
        loop = asyncio.get_running_loop()
        pool = workers._get_chunk_pool()
        a = await workers.build_lit_chunks(first, [(0, 0)])
        self.assertEqual(await loop.run_in_executor(pool, _inspect_worker, first),
                         (1, 0, 9, (), 42))
        self.assertEqual(a, await workers.build_lit_chunks(first, [(0, 0)]))
        self.assertEqual(await loop.run_in_executor(pool, _inspect_worker, first),
                         (1, 9, 9, (), 42))
        b = await workers.build_lit_chunks(second, [(0, 0)])
        self.assertNotEqual(a[0][2], b[0][2])
        self.assertEqual(await loop.run_in_executor(pool, _inspect_worker, second),
                         (2, 9, 18, (), 43))

    async def test_shared_neighbor_cache_avoids_duplicate_generation_and_matches_worker(self):
        from mcserver.modules.lighting import LightingModule
        server = Server(ServerConfig(chunk_workers=2))
        self.addAsyncCleanup(server.shutdown)
        world = server.create_instance('world', LandscapeGenerator(42))
        lighting = LightingModule(world)
        server.install(lighting)
        coords = [(0, 0), (1, 0), (0, 1), (1, 1)]
        packets = await world.chunks_async(coords)
        self.assertEqual(lighting.prepared.misses, 16)
        self.assertEqual(len(lighting.prepared), 16)
        await world.chunks_async([(2, 0), (2, 1)])
        self.assertEqual(lighting.prepared.misses, 20)
        self.assertEqual(lighting.prepared.hits, 8)
        for pos, packet in zip(coords, packets, strict=True):
            center = lighting.prepared.get((world, *pos))
            self.assertIs(packet.section_data, center.section_data)
            self.assertIs(packet.heightmaps, center.heightmaps)
        reference = await server.workers.build_lit_chunks(generator_spec(world), coords)
        expected = {(x, z): (sections, light, heights) for x, z, sections, light, heights in reference}
        self.assertEqual([(p.section_data, p.light_data, p.heightmaps) for p in packets],
                         [expected[pos] for pos in coords])
        world.set_block(5, 180, 5, 1)
        self.assertIsNone(lighting.prepared.get((world, 0, 0)))
        self.assertIsNone(lighting.cached(world, 1, 1))
        self.assertIsNotNone(lighting.cached(world, 2, 0))

    async def test_thread_fallback_has_separate_mutable_caches(self):
        with ThreadPoolExecutor(max_workers=1) as a, ThreadPoolExecutor(max_workers=1) as b:
            first = a.submit(_interp_light, 2000000).result()[2]
            self.assertIs(first, a.submit(_interp_light, 1500000).result()[2])
            self.assertIsNot(first, b.submit(_interp_light, 2000000).result()[2])

    async def test_encoder_key_includes_dimension_geometry(self):
        server = Server(ServerConfig())
        self.addAsyncCleanup(server.shutdown)
        spec = generator_spec(server.create_instance('one', LandscapeGenerator(42)))
        data = list(spec[1])
        data[7:9] = [0, 128]
        alternate = (spec[0], tuple(data), *spec[2:])
        a, _ = _interp_context(spec)
        b, _ = _interp_context(alternate)
        self.assertNotEqual(a.height, b.height)
        self.assertEqual((b.min_y, b.height), (0, 128))


    async def test_worker_reads_use_exact_sections_then_edit_native_fluid(self):
        from unittest.mock import patch
        from mcserver.modules.lighting import LightingModule
        from mcserver.world.encoding import PackedSnapshot
        for lit in (False, True):
            with self.subTest(lighting=lit):
                server = Server(ServerConfig(chunk_workers=1))
                self.addAsyncCleanup(server.shutdown)
                gen = LandscapeGenerator(42)
                world = server.create_instance('world', gen)
                if lit:
                    server.install(LightingModule(world))
                packets = await world.chunks_async([(0, 0), (-1, 0)])
                source = gen.generate(0, 0, world.encoder)
                with patch.object(LandscapeGenerator, 'generate', side_effect=AssertionError), \
                     patch.object(LandscapeGenerator, 'get_block', side_effect=AssertionError):
                    for y in (-64, -63, -15, 0, 38, 65, 319):
                        for x, z in ((0, 0), (3, 13), (15, 15)):
                            self.assertEqual(world.get_block(x, y, z), source.get_block(x, y, z))
                            self.assertEqual(world.get_biome(x, y, z),
                                             source.get_biome(x, y, z, world.encoder.biome_id))
                raw, indexed = world.cache.get((0, 0))
                self.assertIsInstance(indexed, PackedSnapshot)
                self.assertIs(raw, packets[0].section_data)
                self.assertIs(raw, indexed.data)
                self.assertLessEqual(world.cache.bytes_used, world.cache.max_bytes)
                self.assertTrue(world.set_block(1, 64, 1, gen.materials['water'], fluid=True))
                self.assertIsNone(world.cache.get((0, 0)))
                self.assertEqual(world.get_block(1, 64, 1), gen.materials['water'])
                self.assertTrue(world.set_block(1, 64, 1, 0))
                world.reset_blocks()
                self.assertEqual(world.get_block(0, -63, 0), source.get_block(0, -63, 0))

    async def test_packed_reads_cover_padded_words_and_global_palettes(self):
        from mcserver.world.encoding import PackedSnapshot
        server = Server()
        self.addAsyncCleanup(server.shutdown)
        encoder = server.create_instance('sample').encoder
        chunk = ChunkBlocks(encoder.min_y, encoder.height)
        chunk.set_biomes(list(range(64)))
        for si, count in enumerate((1, 16, 17, 33, 65, 129, 257)):
            for i in range(4096):
                chunk.set_block(i & 15, encoder.min_y + si * 16 + (i >> 8), (i >> 4) & 15,
                                1 + i % count, fluid=(i % count == 0))
        data = PackedSnapshot(encoder.encode_chunk(chunk), encoder)
        for si in range(7):
            for i in range(4096):
                pos = i & 15, encoder.min_y + si * 16 + (i >> 8), (i >> 4) & 15
                self.assertEqual(data.get_block(*pos), chunk.get_block(*pos))
                self.assertEqual(data.get_biome(*pos, 0), chunk.get_biome(*pos))


class StructureTests(unittest.TestCase):
    def test_sparse_and_stamped_reads_keep_air_fluids_order_and_boundaries(self):
        blocks = {(-1, -1, -1): MAX_STATE, (-15, -15, -15): 1, (-1, 0, -1): 0,
                  (0, 1, 0): 3, (-16, -16, -16): 5, (-16, 16, -16): 6}
        fluids = {(-15, -15, -15)}
        packed = StructureBlocks(blocks, fluids)
        self.assertEqual(dict(packed), blocks)
        self.assertEqual(set(packed.positions(fluid_only=True)), fluids)
        self.assertIsNone(packed.get((-2, -1, -1)))
        self.assertIsNone(packed.get((16, 1, 0)))
        actual, expected = ChunkBlocks(-16, 32), ChunkBlocks(-16, 32)
        for chunk in (actual, expected):
            chunk.set_block(15, 0, 15, 2)
        packed.stamp(actual, -1, -1)
        for pos, state in blocks.items():
            x, y, z = pos
            if x // 16 == z // 16 == -1 and -16 < y < 16:
                expected.set_block(x % 16, y, z % 16, state, fluid=pos in fluids)
        self.assertEqual(actual.get_block(15, 0, 15), 0)
        self.assertEqual(actual.get_block(0, -16, 0), 0)
        for i, section in expected._sections.items():
            other = actual._sections[i]
            self.assertEqual(other.palette, section.palette)
            self.assertEqual(other.value(273), section.value(273))
            self.assertEqual(other.value(4095), section.value(4095))
