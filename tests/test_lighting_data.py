import json
from pathlib import Path
import unittest

from mcserver.interaction_data import interaction_data
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.light import LightUpdate
from mcserver.world.light_data import light_data
from mcserver.world.lighting import encode_light, FULL_LAYER
from light_helpers import light_layers


def state(name, **properties):
    return interaction_data().by_name[name].state(**properties)


class NativeLightDataTests(unittest.TestCase):
    def test_selected_native_states_preserve_every_light_face_and_height_predicate(self):
        data = light_data()
        reference = json.loads((Path(__file__).parent / 'data/lighting_reference.json').read_text(encoding='utf-8'))
        self.assertEqual(reference['sources']['native_edges_verified'], 537714)
        for row in reference['fixtures']:
            index = row['id']
            self.assertEqual(data.properties[index], row['dampening'] | row['emission'] << 4, row['state'])
            self.assertEqual(data.heights[index], row['height_flags'], row['state'])
            pattern = data.state_patterns[index]
            self.assertEqual(list(data.patterns[pattern*6:pattern*6+6]), row['faces'], row['state'])
        self.assertEqual(data.heightmap_ids, (1, 4, 5))
        self.assertEqual(sum(map(len, (data.properties, data.heights, data.patterns,
                                      data.state_patterns, data.occlusion))), 90202)

    def test_native_dynamic_emission_and_water_dampening(self):
        data = light_data()
        self.assertEqual(data.properties[state('water', level=0)], 1)
        self.assertEqual(data.properties[state('redstone_torch', lit=False)], 0)
        self.assertEqual(data.properties[state('redstone_torch', lit=True)], 7 << 4)
        self.assertEqual(data.properties[state('redstone_lamp', lit=True)], 15 | 15 << 4)
        self.assertEqual(data.properties[state('candle', candles=4, lit=True, waterlogged=False)], 12 << 4)
        self.assertEqual(data.properties[state('light', level=7, waterlogged=False)] >> 4, 7)

    def test_slab_faces_are_directional_and_pair_operation_is_symmetric(self):
        data = light_data()
        bottom = data.state_patterns[state('stone_slab', type='bottom', waterlogged=False)]
        top = data.state_patterns[state('stone_slab', type='top', waterlogged=False)]
        self.assertTrue(data.occludes(bottom, 0, 0))
        self.assertFalse(data.occludes(bottom, 0, 1))
        self.assertTrue(data.occludes(top, 0, 1))
        self.assertFalse(data.occludes(top, 0, 0))
        for source in range(len(data.patterns)//6):
            for target in range(len(data.patterns)//6):
                for direction in range(6):
                    self.assertEqual(data.occludes(source, target, direction),
                                     data.occludes(target, source, direction ^ 1))

    def test_update_light_target_id_varints_masks_nibbles_and_no_trust_edges(self):
        self.assertEqual(LightUpdate.ID, 0x30)
        layer = bytearray(2048)
        layer[0] = 2 | 13 << 4
        wire = encode_light((bytes(layer), None, FULL_LAYER), (None, None, None))
        packet = LightUpdate(-17, 23, wire)
        writer = PacketWriter()
        packet.write(writer)
        reader = PacketReader(writer.getvalue())
        self.assertEqual((reader.read_varint(), reader.read_varint()), (-17, 23))
        sky, block = light_layers(reader.read_rest(), height=16)
        self.assertEqual(sky[0][0] & 15, 2)
        self.assertEqual(sky[0][0] >> 4, 13)
        self.assertEqual(sky[2], FULL_LAYER)
        self.assertEqual(block, [None]*3)
