from collections import deque
import unittest

from mcserver import LandscapeGenerator, Server
from mcserver.game_data import game_data
from mcserver.world import geology


class CaveTests(unittest.TestCase):
    def setUp(self):
        self.g = LandscapeGenerator(42)
        self.world = Server().create_instance('caves', self.g)
        self.encoder = self.world.encoder

    def test_packed_noise_rows_match_independent_point_samples(self):
        from mcserver.world.caves import _fill_lattice_octave, _smooth_noise3
        for seed, x, y, z in ((42, -16, -60, 0), (-73, -64, -8, -48),
                               (1234567, 29999968, 168, -29999984)):
            for sx, sy, salt in ((48, 24, 811), (20, 12, 823), (28, 16, 853),
                                 (28, 16, 863), (16, 12, 877), (16, 12, 887)):
                rows = _fill_lattice_octave(seed, x, y, z, 41, sx, sy, salt)
                expected = [_smooth_noise3(seed, x+dx, y+dy, z+dz, sx, sy, salt)
                            for dy in range(0, 164, 4) for dz in range(0, 20, 4)
                            for dx in range(0, 20, 4)]
                self.assertEqual(rows, expected)

    def test_bulk_rock_samples_match_scalar_hash_including_custom_generator(self):
        class CustomLandscape(LandscapeGenerator):
            def _hash(self, x, z, salt=0):
                return (x ^ z ^ salt) & 0xFFFFFFFF

        for generator in (self.g, LandscapeGenerator(-1), CustomLandscape(0)):
            for x0, z0, salt in ((0, 0, 0), (-32, 48, 208), (29999968, -29999984, 518)):
                values = [generator._hash(x0+x, z0+z, salt) for z in range(16) for x in range(16)]
                self.assertEqual(generator._rock_samples(x0, z0, salt), bytes(v & 255 for v in values))
                self.assertEqual(generator._rock_samples(x0, z0, salt, bedrock=True),
                                 bytes(v % 5 for v in values))

    def test_density_grid_matches_independent_vertices_at_band_edges(self):
        from mcserver.world.caves import _density_grid, _vertex_open
        for seed, sea, x, z in ((42, 62, -16, 32), (0, 63, 0, 0),
                                 (708, -48, 16, -32), (-73, 287, 29999968, -29999984)):
            lo = (sea - 122) & ~3
            grid = _density_grid(seed, sea, x, z, lo, 42)
            expected = [_vertex_open(seed, sea, x+dx, y, z+dz)
                        for y in range(lo, lo + 168, 4)
                        for dz in range(0, 20, 4) for dx in range(0, 20, 4)]
            self.assertEqual(grid, expected)

    def test_noise_spans_match_every_scalar_block_including_partial_top_cells(self):
        from mcserver.world.caves import noise_carve_spans, noise_carved_at
        for seed, sea, x, z, top in ((42, 62, -16, 0, 99), (-73, 63, 32, -48, 66),
                                      (0, -48, -32, -16, -32), (123, 287, 0, 16, 317)):
            low = max(-63, sea - 122) & ~3
            high = min(top, sea + 36)
            actual = [bytearray(256) for _ in range(high - low + 1)]
            last = [low - 2] * 256
            for lx, lz, start, end in noise_carve_spans(seed, sea, x, z, -64, top):
                col = lz * 16 + lx
                self.assertGreater(start, last[col] + 1)
                self.assertLessEqual(start, end)
                self.assertLessEqual(end, high)
                last[col] = end
                for y in range(start, end + 1):
                    actual[y-low][col] = 1
            for y, layer in enumerate(actual, low):
                expected = bytes(noise_carved_at(seed, sea, x+dx, y, z+dz)
                                 for dz in range(16) for dx in range(16))
                self.assertEqual(layer, expected, (seed, sea, x, z, y))

    def test_noise_masks_use_strict_positive_and_keep_all_open_runs(self):
        from unittest.mock import patch
        from mcserver.world.caves import noise_carve_spans
        # Vertical interpolation crosses exactly zero at Y=2 and Y=14.
        grid = [density for density in (-1, 1, 1, 1, -1, -1, 1) for _ in range(25)]
        with patch('mcserver.world.caves._density_grid', return_value=grid):
            spans = list(noise_carve_spans(42, 62, 0, 0, -1, 23))
        self.assertEqual(sorted(spans), [(x, z, start, end) for x in range(16) for z in range(16)
                                          for start, end in ((3, 13), (23, 23))])

    def test_surface_entrance_connects_to_deep_floor_and_exposed_ore(self):
        # Seed 42, region (-2,4). The surface shaft drops to a landing at
        # Y=30. Test walking from that landing, not the safety of the drop.
        chunks = {(x,z):self.g.generate(x-8,z+16,self.encoder)
                  for x in range(4) for z in range(4)}
        def block(x,y,z):
            return chunks[x//16,z//16].get_block(x%16,y,z%16)

        x,z = 36,33
        y = self.g.height_at(x-128,z+256)
        self.assertGreater(y,self.g.sea_level)
        self.assertEqual(block(x,y,z),0)
        while block(x,y-1,z) == 0:
            y -= 1
        self.assertEqual(y,30)
        self.assertEqual(self.g.spawn(x-128,z+256),(x-127.5,y+1.,z+256.5))
        start = (x,y,z)
        queue, seen = deque([start]), {start}
        ore_ids = {v for k,v in self.g.geology.items() if k.endswith('_ore')}
        exposed = False
        while queue:
            x,y,z = queue.popleft()
            for u,v in ((x-1,z),(x+1,z),(x,z-1),(x,z+1)):
                if not 0 <= u < 64 or not 0 <= v < 64:
                    continue
                exposed |= block(u,y,v) in ore_ids or block(u,y+1,v) in ore_ids
                for h in (y,y+1,y-1):
                    if not block(u,h-1,v) or block(u,h,v) or block(u,h+1,v):
                        continue
                    if (h>y and block(x,y+2,z)) or (h<y and block(u,y+1,v)):
                        continue
                    pos = (u,h,v)
                    if pos not in seen:
                        seen.add(pos)
                        queue.append(pos)
        self.assertLessEqual(min(pos[1] for pos in seen),0)
        self.assertTrue(exposed)

    def test_passages_cross_region_faces_in_both_layers(self):
        # The two adjoining regions are generated in reverse spatial order.
        for zchunk in range(4):
            east = self.g.generate(0,zchunk,self.encoder)
            west = self.g.generate(-1,zchunk,self.encoder)
            if zchunk == 0:
                pairs = set()
            for z in range(16):
                for y in range(-12,54):
                    vz = 16*zchunk+z
                    a,b = west.get_block(15,y,z),east.get_block(0,y,z)
                    self.assertEqual((a,b),(self.g.get_block(-1,y,vz,self.encoder),
                                             self.g.get_block(0,y,vz,self.encoder)))
                    if a==b==0 and west.get_block(15,y+1,z)==east.get_block(0,y+1,z)==0:
                        pairs.add(y)
        self.assertTrue(any(y<10 for y in pairs))
        self.assertTrue(any(y>30 for y in pairs))

    def test_bulk_rock_transitions_follow_point_samples_and_preserve_cave_voids(self):
        for sea in (-48, -2, 0, 62, 287):
            g = LandscapeGenerator(-834, sea_level=sea)
            low = self.encoder.min_y
            # Simulate pre-existing carved air and lava as well as untouched rock.
            layer = (g.rock_boundary - low) // 16
            base = bytearray(4096)
            deep = {0: base}
            if layer >= 0:
                indices = deep.setdefault(layer, bytearray(4096))
                indices[::8] = bytes((2, 3)) * 256
            geology.blend_rock(g, -3, 2, low, deep, base, 1)
            for i in range(5*256):
                x, y, z = -48+(i&15), low+(i>>8), 32+((i>>4)&15)
                self.assertEqual(base[i] == 1, g._hash(x,z,271+y) % 5 < low+5-y)
            if layer >= 0:
                for i in range(8*256):
                    if not layer and base[i] == 1:
                        continue
                    x, y, z = -48+(i&15), g.rock_boundary+(i>>8), 32+((i>>4)&15)
                    expected = 2 + ((i>>3)&1) if i%8 == 0 else 4 * geology.is_deepslate_at(g,x,y,z)
                    self.assertEqual(indices[i], expected)
            else:
                self.assertEqual(set(deep), {0})

    def test_low_sea_level_preserves_bedrock_and_submerged_columns(self):
        g = LandscapeGenerator(42,sea_level=self.encoder.min_y+16)
        wet = 0
        for cx,cz in ((-128,-128),(-40,-128),(-36,-128),(-17,19)):
            chunk = g.generate(cx,cz,self.encoder)
            for x in range(16):
                for z in range(16):
                    wx,wz = cx*16+x,cz*16+z
                    self.assertEqual(chunk.get_block(x,self.encoder.min_y,z),g.materials['bedrock'])
                    h = g.height_at(wx,wz)
                    if h >= g.sea_level:continue
                    wet += 1
                    for y in range(h-3,h+1):
                        self.assertNotEqual(chunk.get_block(x,y,z),0)
                    for y in range(h+1,g.sea_level+1):
                        state = chunk.get_block(x,y,z)
                        self.assertTrue(game_data().fluid(state))
                        self.assertEqual(state, g.get_block(wx,y,wz,self.encoder))
                    self.assertEqual(chunk.get_block(x,g.sea_level,z),g.materials['water'])
        self.assertGreater(wet,0)

    def test_chamber_minerals_match_sampling_and_keep_exposed_ores(self):
        rocks = {self.g.geology[name] for name in ('tuff','calcite','dripstone_block')}
        found = set()
        for cx,cz in ((2,2),(-19,18),(-18,18),(5,5),(6,6),(9,10),(10,9)):
            solid = LandscapeGenerator(42,caves=False).generate(cx,cz,self.encoder)
            chunk = self.g.generate(cx,cz,self.encoder)
            for y in (*range(-8,5), *range(34,45)):
                for z in range(16):
                    for x in range(16):
                        value = chunk.get_block(x,y,z)
                        if value not in rocks:continue
                        # Tuff pockets also occur independently of cave seams.
                        host = solid.get_block(x,y,z)
                        self.assertIn(host, (self.g.materials['stone'], self.g.geology['deepslate'],
                                             self.g.geology['tuff']))
                        self.assertEqual(self.g.get_block(cx*16+x,y,cz*16+z,self.encoder),value)
                        if host != value:
                            found.add(value)
        self.assertTrue(found)
