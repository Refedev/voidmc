import json
from pathlib import Path
import unittest

from mcserver.world.spawning import spawning_data
from mcserver.world.lighting import encode_light,sample_light
from mcserver.interaction_data import interaction_data


class SpawnDataTests(unittest.TestCase):
    def test_native_sky_samples_and_period_wrap_match_exported_fixtures(self):
        data=spawning_data()
        meta=json.loads((Path(__file__).parents[1]/'mcserver/data/spawning.json').read_text())
        for tick,darken in meta['sky_fixtures']:self.assertEqual(data.sky_darken(tick),darken)
        self.assertEqual(data.sky_darken(6000),0);self.assertEqual(data.sky_darken(18000),11)

    def test_native_floor_and_empty_rules_exclude_tags_and_danger(self):
        data=spawning_data();blocks=interaction_data().by_name
        self.assertTrue(data.flags[blocks['stone'].default]&1)
        self.assertFalse(data.flags[blocks['oak_leaves'].default]&1)
        self.assertTrue(data.flags[blocks['air'].default]&2)
        for name in ('fire','soul_fire','rail','lava','water','redstone_block','cactus','powder_snow','wither_rose'):
            self.assertFalse(data.flags[blocks[name].default]&2,name)

    def test_native_biome_zombie_weight_and_absence_are_preserved(self):
        data=spawning_data();self.assertEqual(len(data.biomes),65)
        self.assertEqual(data.biomes['minecraft:plains'],(90,515,4,4))
        self.assertEqual(data.biomes['minecraft:the_end'][0],0)


class LightSampleTests(unittest.TestCase):
    def test_nibble_parity_negative_coordinates_and_padding_sections(self):
        sky=[None]*26;block=[None]*26
        layer=bytearray(2048);layer[0]=0x72;layer[-1]=0xd3;sky[1]=bytes(layer);block[24]=bytes(layer)
        raw=encode_light(sky,block)
        self.assertEqual(sample_light(raw,-16,-64,-16),(2,0))
        self.assertEqual(sample_light(raw,-15,-64,-16),(7,0))
        self.assertEqual(sample_light(raw,-1,319,-1),(0,13))

    def test_multiple_mask_words_include_bit63_without_sign_error(self):
        sky=[None]*66;block=[None]*66;sky[63]=b'\x88'*2048;sky[64]=b'\x99'*2048
        raw=encode_light(sky,block)
        self.assertEqual(sample_light(raw,0,992,0,min_y=0,height=1024),(8,0))
        self.assertEqual(sample_light(raw,0,1008,0,min_y=0,height=1024),(9,0))

    def test_bad_coordinates_and_truncated_snapshot_are_rejected(self):
        raw=encode_light([None]*26,[None]*26)
        for y in (-65,320):
            with self.assertRaises(ValueError):sample_light(raw,0,y,0)
        with self.assertRaises(Exception):sample_light(raw[:-1],0,0,0)
