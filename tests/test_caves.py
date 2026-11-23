from collections import deque
import unittest

from mcserver import LandscapeGenerator, Server


class CaveTests(unittest.TestCase):
    def setUp(self):
        self.g = LandscapeGenerator(42)
        self.world = Server().create_instance('caves', self.g)
        self.encoder = self.world.encoder

    def test_surface_entrance_connects_to_deep_floor_and_exposed_ore(self):
        # Seed 42, region (-5,4). Search the generated blocks without using
        # the generator's tunnel descriptors to establish reachability.
        chunks = {(x,z):self.g.generate(x-20,z+16,self.encoder)
                  for x in range(4) for z in range(4)}
        def block(x,y,z):
            return chunks[x//16,z//16].get_block(x%16,y,z%16)

        x,z = 56,31
        y = self.g.height_at(x-320,z+256)
        self.assertEqual(block(x,y,z),0)
        while block(x,y-1,z) == 0:
            y -= 1
        self.assertEqual(self.g.spawn(x-320,z+256),(x-319.5,y+1.,z+256.5))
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
                        self.assertEqual(chunk.get_block(x,y,z),g.materials['water'])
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
                        self.assertIn(solid.get_block(x,y,z),
                                      (self.g.materials['stone'],self.g.geology['deepslate']))
                        self.assertEqual(self.g.get_block(cx*16+x,y,cz*16+z,self.encoder),value)
                        found.add(value)
        self.assertTrue(found)
