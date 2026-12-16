"""Native 26.1 shore states, sampler consistency and lit chunks over TCP."""
from collections import Counter
import json
from pathlib import Path
import unittest

from mcserver import LandscapeGenerator, Server, ServerConfig
from mcserver.game_data import game_data
from mcserver.modules.lighting import LightingModule
from mcserver.protocol.buffer import PacketReader
from mcserver.world.light_data import light_data
from light_helpers import level
from test_lighting_tcp import chunk_fields
from test_visibility import RecordingClient
from test_worldgen_tcp import section_biomes


NATIVE = json.loads((Path(__file__).parent/'data/shore_native.json').read_bytes())
CARDINAL = ((1, 0), (-1, 0), (0, 1), (0, -1))
LILY = (-19, 63, -56)
FIREFLY = (-61, 65, -70)


class WetlandsTests(unittest.TestCase):
    def setUp(self):
        self.generator = LandscapeGenerator(-681)
        self.encoder = Server().create_instance('wetlands').encoder

    def test_native_ids_and_light_values(self):
        materials = self.generator.materials
        for name, state in NATIVE['grounds'].items():
            self.assertEqual(materials[name], state)
        for name, (state, emission) in NATIVE['plants'].items():
            self.assertEqual(materials[name], state)
            self.assertFalse(game_data().fluid(state))
            self.assertEqual(light_data().properties[state] >> 4, emission)
        self.assertEqual(self.encoder.biome_ids['minecraft:swamp'], 54)

    def test_generated_plants_have_native_support(self):
        g, e = self.generator, self.encoder
        plants = {state: name for name, (state, _) in NATIVE['plants'].items()}
        support = {(plant, ground, adjacent, flooded): allowed
                   for plant, ground, adjacent, flooded, allowed in NATIVE['support']}
        counts = Counter()
        for cx, cz in ((-2, -4), (-7, -2), (-10, 0), (-4, -5)):
            chunk = g.generate(cx, cz, e)
            for lz in range(16):
                for lx in range(16):
                    x, z = cx*16+lx, cz*16+lz
                    for y in range(g.sea_level+1, g.sea_level+6):
                        state = chunk.get_block(lx, y, lz)
                        if state not in plants:
                            continue
                        name = plants[state]
                        if name == 'short_grass' and g.biome_at(x, z) != 'swamp':
                            continue
                        ground = chunk.get_block(lx, y-1, lz)
                        if name == 'sugar_cane':
                            neighbors = [g.get_block(x+dx, y-1, z+dz, e) for dx, dz in CARDINAL]
                        else:
                            neighbors = [0]
                        self.assertTrue(any(support.get((state, ground, neighbor, False), False)
                                            for neighbor in neighbors), (name, x, y, z, ground, neighbors))
                        counts[name] += 1
        self.assertEqual(set(counts), set(NATIVE['plants']))

    def test_sampled_quart_biomes_and_blocks_match_at_different_sea_levels(self):
        e = self.encoder
        for seed, cx, cz in ((-681, -2, -4), (7, -8, -15), (42, -4, -3)):
            for sea in (e.min_y+16, 62, e.min_y+e.height-33):
                g = LandscapeGenerator(seed, sea_level=sea, caves=False, sample_cache_bytes=0)
                chunk = g.generate(cx, cz, e)
                for lx, lz in ((0, 0), (2, 9), (15, 0), (15, 15), (8, 13), (6, 4)):
                    x, z = cx*16+lx, cz*16+lz
                    ground = g.height_at(x, z)
                    for y in range(ground-3, max(ground, sea)+10):
                        self.assertEqual(g.get_block(x, y, z, e), chunk.get_block(lx, y, lz), (seed, sea, x, y, z))
                    self.assertEqual(g.get_biome(x, sea, z, e), chunk.get_biome(lx, sea, lz, e.biome_id))
                self.assertIsNone(g._samples)

    def test_seed42_cane_uses_the_water_across_the_negative_chunk_border(self):
        g, e = LandscapeGenerator(42), self.encoder
        pos = (-49, 63, -44)
        x, y, z = pos
        wet = {(x+dx, z+dz) for dx, dz in CARDINAL
               if g.get_block(x+dx, y-1, z+dz, e) == g.materials['water']}
        self.assertEqual(wet, {(-48, -44)})
        left, right = g.generate(-4, -3, e), g.generate(-3, -3, e)
        self.assertEqual(left.get_block(15, y, z%16), g.materials['sugar_cane'])
        self.assertEqual(right.get_block(0, y-1, z%16), g.materials['water'])
        self.assertEqual(left.get_block(15, y, z%16), g.get_block(*pos, e))
        self.assertNotEqual(g.biome_at(x, z), 'swamp')

    def test_broad_oak_crown_reaches_both_chunks(self):
        g, e = self.generator, self.encoder
        x, z = 34, -52
        tree, = [row for row in g._trees(x, x, z, z) if row[:2] == (x, z)]
        _, _, ground, wood, (trunk, crown), _nest = tree
        self.assertEqual((ground, wood, len(trunk), crown[0][3]), (62, 'oak', 7, 3))
        left, right = g.generate(1, -4, e), g.generate(2, -4, e)
        self.assertEqual(right.get_block(x%16, ground+len(trunk), z%16), g.materials['oak_log'])
        for wx in range(29, 39):
            for wz in range(-55, -48):
                for y in range(ground+1, ground+11):
                    chunk = left if wx < 32 else right
                    self.assertEqual(chunk.get_block(wx%16, y, wz%16), g.get_block(wx, y, wz, e))
        self.assertEqual(left.get_block(15, 67, z%16), g.materials['oak_leaves'])

    def test_terrain_tables_are_shared_and_seed_cache_remains_separate(self):
        g, other = self.generator, LandscapeGenerator(42)
        for field in ('materials', 'geology', '_palette', '_codes', '_runs', '_plant_codes', '_plant_states'):
            self.assertIs(getattr(g, field), getattr(other, field))
        with self.assertRaises(TypeError):
            g._codes['air'] = 1
        g.get_block(*LILY, self.encoder)
        self.assertIsNotNone(g._samples)
        self.assertIsNone(other._samples)
        g.seed = 42
        self.assertIsNone(g._samples)
        self.assertEqual(g.get_block(*LILY, self.encoder), other.get_block(*LILY, self.encoder))


class WetlandsTCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_chunk_sends_wetland_palettes_fluid_counts_and_light(self):
        server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        generator = LandscapeGenerator(-681)
        world = server.create_instance('wetlands', generator, spawn=(-39.5, 70., -57.5))
        server.default_instance = world
        lighting = LightingModule(world, coalesce_delay=.001)
        server.install(lighting)
        listener = await server.start()
        client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        try:
            await client.configure('Wetlands')
            await client.load()
            bodies = {}
            for name, body in client.packets:
                if name == 'map_chunk':
                    reader = PacketReader(body)
                    bodies[reader.read_int(), reader.read_int()] = body
            for position, plant in ((LILY, 'lily_pad'), (FIREFLY, 'firefly_bush')):
                x, y, z = position
                key = x//16, z//16
                body = bodies[key]
                coordinate, (_, (_, block_light), raw), _ = chunk_fields(body)
                self.assertEqual(coordinate, key)
                _, entries = section_biomes(body)
                decoded = world.encoder.decode_chunk(raw)
                self.assertEqual(decoded.get_block(x%16, y, z%16), generator.materials[plant])
                expected = generator.generate(*key, world.encoder)
                for section, (blocks, fluids, _, biomes) in enumerate(entries):
                    native = expected._sections.get(section)
                    self.assertEqual((blocks, fluids), (native.nonair, native.fluids) if native else (0, 0))
                    self.assertIn(54, biomes)
                    self.assertGreater(len(set(biomes)), 1)
                if plant == 'firefly_bush':
                    self.assertEqual(level(block_light, x, y, z), 2)
                else:
                    self.assertEqual(decoded.get_block(x%16, y-1, z%16), generator.materials['water'])
        finally:
            await client.close()
            await server.shutdown()
        self.assertFalse(server.connections or server._tasks or listener.is_serving())
