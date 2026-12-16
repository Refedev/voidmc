"""Submerged columns, native water ownership and lit 26.1 play traffic."""
from collections import Counter
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
import unittest

from mcserver import CommandEvent, LandscapeGenerator, Server, ServerConfig
from mcserver.game_data import game_data
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import BlockInteractionRules, PlanRejected
from mcserver.modules.creative import CreativeModule
from mcserver.modules.lighting import LightingModule
from mcserver.protocol.buffer import PacketWriter
from mcserver.protocol.packets.gameplay import PlayerDigging, write_position
from mcserver.world.light_data import light_data
from light_helpers import level
from test_interactions import parse_changes
from test_lighting_tcp import chunk_fields
from test_visibility import RecordingClient
from test_worldgen_tcp import section_biomes


class OceanTests(unittest.TestCase):
    def setUp(self):
        self.g = LandscapeGenerator(42)
        self.w = Server().create_instance("sea", self.g)
        self.e = self.w.encoder
        self.data = interaction_data()

    def test_native_ids_source_water_and_light(self):
        root = Path(__file__).resolve().parents[1]
        fixture = json.loads((root / 'tests/data/aquatic_native.json').read_bytes())
        source = (root / 'tools/ExportAquatic.java').read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(), fixture['exporter_sha256'])
        self.assertEqual(len(fixture['states']), 27)
        rules = BlockInteractionRules()
        for name, (state, wet, source_water, emission) in fixture['states'].items():
            with self.subTest(material=name):
                self.assertEqual(self.g.materials[name], state)
                self.assertEqual(state in self.g._fluid_states, wet)
                self.assertEqual(rules.still_water(state), source_water)
                self.assertEqual(light_data().properties[state] >> 4, emission)

    def test_nine_shared_samples_only_in_warm_water(self):
        g = self.g
        for cx, cz in ((-52, -128), (3, -3), (0, 0), (17218, -19281)):
            with patch.object(LandscapeGenerator, '_hash', wraps=g._hash) as sample:
                grid = g._grid(cx, cz, 8, 187)
                self.assertEqual(sample.call_count, 9)
            self.assertEqual(grid, [g._noise(cx*16+x, cz*16+z, 8, 187)
                                    for z in range(16) for x in range(16)])
        with patch.object(LandscapeGenerator, '_grid', wraps=g._grid) as grid:
            g.generate(-72, -128, self.e)
            self.assertFalse(any(call.args[2] == 8 for call in grid.call_args_list))
            g.generate(-52, -128, self.e)
            self.assertEqual(sum(call.args[2] == 8 for call in grid.call_args_list), 1)

    def test_biome_placement_support_and_native_fluid_flags(self):
        self.assertIs(self.g._beds, LandscapeGenerator(-7)._beds)
        basic = game_data()
        self.assertEqual(self.g._fluid_states, {s for s in self.g._palette if basic.fluid(s)})
        for cx, cz, expected in ((-52, -128, "sea_pickle"), (-72, -128, "kelp"),
                                 (-16, -128, "kelp"), (-36, -128, "seagrass")):
            seen = Counter()
            chunk = self.g.generate(cx, cz, self.e)
            heights, _ = self.g._heights(cx, cz, with_kinds=True)
            for i, h in enumerate(heights):
                lx, lz = i & 15, i >> 4
                wx, wz = cx * 16 + lx, cz * 16 + lz
                for y in range(h+1, self.g.sea_level+1):
                    state = chunk.get_block(lx, y, lz)
                    si, index = chunk._position(lx, y, lz)
                    self.assertEqual(chunk._sections[si].value(index) & 1, basic.fluid(state))
                    block = self.data.block(state)
                    name = block.name
                    seen[name] += 1
                    if y == self.g.sea_level:
                        self.assertEqual(name, "water")
                    if name == "water":
                        continue
                    self.assertEqual(state, self.g.get_block(wx, y, wz, self.e))
                    below = chunk.get_block(lx, y-1, lz)
                    above = self.data.block(chunk.get_block(lx, y+1, lz))
                    if name == "kelp_plant":
                        self.assertIn(above.name, ("kelp", "kelp_plant"))
                    if name == "kelp":
                        self.assertIn(block.properties(state)["age"], range(20, 24))
                        self.assertEqual(above.name, "water")
                        self.assertIn(self.g.biome_at(wx, wz), ("ocean", "cold_ocean"))
                    if "coral" in name or name == "sea_pickle":
                        self.assertEqual(self.g.biome_at(wx, wz), "warm_ocean")
                        self.assertTrue(self.data.supports(below, 1))
                        self.assertEqual(basic.fluid(state), not name.endswith("_block"))
                    if name == "tall_seagrass":
                        dy = 1 if block.properties(state)["half"] == "lower" else -1
                        other = chunk.get_block(lx, y+dy, lz)
                        self.assertIs(self.data.block(other), block)
                        self.assertNotEqual(other, state)
            self.assertGreater(seen[expected], 0)

    def test_sampling_seams_caches_and_disable(self):
        # Compare sparse and bulk reads on both sides of each border.
        for seed, sea in ((42, 62), (42, 65), (-84, -48)):
            g = LandscapeGenerator(seed, sea_level=sea, sample_cache_entries=0)
            raw = LandscapeGenerator(seed, sea_level=sea, surface_details=False)
            for cx in (-53, -52, -51):
                chunk = g.generate(cx, -128, self.e)
                plain = raw.generate(cx, -128, self.e)
                self.assertEqual(plain.biomes, chunk.biomes)
                with patch.object(LandscapeGenerator, 'generate', side_effect=AssertionError):
                    for lx in (0, 15):
                        for lz in range(16):
                            x, z = cx*16+lx, -2048+lz
                            for y in range(g.height_at(x,z)+1, sea+1):
                                self.assertEqual(g.get_block(x,y,z,self.e), chunk.get_block(lx,y,lz))
                                self.assertEqual(plain.get_block(lx,y,lz), raw.materials['water'])
                                self.assertEqual(raw.get_block(x,y,z,self.e), raw.materials['water'])

    def test_harvest_restores_water_and_updates_tip(self):
        rules = BlockInteractionRules()
        water = self.g.materials['water']
        x, z = -1152, -2048
        before = self.w.chunk(x >> 4, z >> 4).section_data
        plan = rules.break_block(self.w, (x,56,z))
        self.assertEqual(plan.changes, {(x,55,z):self.data.by_name['kelp'].default,
                                      **{(x,y,z):water for y in (56,57,58)}})
        self.w.set_blocks(((*pos,state,game_data().fluid(state)) for pos,state in plan.changes.items()),
                          expected=plan.expected)
        after = self.w.chunk(x >> 4, z >> 4).section_data
        self.assertNotEqual(before, after)
        self.assertEqual(self.e.decode_chunk(after).get_block(0,56,0), water)
        for y in (58,59):
            plan = rules.break_block(self.w, (-826,y,-2039))
            self.assertEqual(plan.changes, {(-826,58,-2039):water, (-826,59,-2039):water})
        plan = rules.break_block(self.w, (-828,57,-2044))
        self.assertEqual(plan.changes[(-828,58,-2044)], water)

    def test_planting_requires_sources_and_support(self):
        rules = BlockInteractionRules()
        world = Server().create_instance("tank")
        blocks = self.data.by_name
        def plant(name):
            return rules.place(world, (0,60,0), 1, (.5,1.,.5), 0, 0, blocks[name].default)
        world.set_block(0,60,0,blocks["sand"].default)
        with self.assertRaises(PlanRejected):
            plant("kelp")
        world.set_block(0,61,0,blocks['water'].default,fluid=True)
        self.assertEqual(plant("kelp").changes[(0,61,0)], blocks['kelp'].default)
        with self.assertRaises(PlanRejected):
            plant("tall_seagrass")
        world.set_block(0,62,0,blocks['water'].default,fluid=True)
        self.assertEqual(len(plant("tall_seagrass").changes), 2)
        world.set_block(0,60,0,blocks['magma_block'].default)
        with self.assertRaises(PlanRejected):
            plant("kelp")


class OceanTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_lit_reef_counts_and_creative_harvest(self):
        server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_workers=2))
        self.addAsyncCleanup(server.shutdown)
        g = LandscapeGenerator(42)
        pos = (54,58,-47)
        w = server.create_instance('reef', g, game_mode=1, spawn=(54.5,59.,-46.5))
        server.default_instance = w
        server.install(CreativeModule())
        server.install(LightingModule(w, coalesce_delay=.001))
        server.events.on(CommandEvent, lambda e: e.player.send_message("barrier"))
        sock = (await server.start()).sockets[0]
        client = await RecordingClient.open(sock.getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure('Diver')
        await client.load()
        await client.barrier()
        body = await client.until('map_chunk')
        key, (_, (_, block_light), raw), _ = chunk_fields(body)
        self.assertEqual(key, (3,-3))
        self.assertEqual(raw, w.encoder.encode_chunk(g.generate(*key, w.encoder)))
        decoded = w.encoder.decode_chunk(raw)
        x,y,z = pos
        state = decoded.get_block(x & 15, y, z & 15)
        self.assertEqual(state, interaction_data().by_name['sea_pickle'].state(pickles=2, waterlogged=True))
        self.assertEqual(level(block_light, *pos), light_data().properties[state] >> 4)
        self.assertGreater(level(block_light, *pos), 0)
        _, entries = section_biomes(body)
        section = (y-w.encoder.min_y)//16
        bottom = w.encoder.min_y + section*16
        fluid = game_data().fluid
        count = sum(fluid(decoded.get_block(i&15,bottom+(i>>8),(i>>4)&15)) for i in range(4096))
        self.assertEqual(entries[section][1], count)
        start = len(client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, pos)
        writer.write_byte(1).write_varint(73)
        await client.send(PlayerDigging.ID, writer.getvalue())
        await client.barrier()
        self.assertEqual(w.get_block(*pos), g.materials['water'])
        self.assertEqual(parse_changes(client.packets[start:])[pos], g.materials['water'])
        self.assertEqual(w._modified[key]._sections[section].fluids, count)
