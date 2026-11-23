import json
from pathlib import Path
import unittest

from mcserver.game_data import game_data
from mcserver.world.food import food_data
from mcserver.protocol.packets import effects
from mcserver.protocol.buffer import PacketWriter
from mcserver.protocol.buffer import PacketReader,ProtocolError
from mcserver.protocol.packets.gameplay import ItemStack,read_untrusted_slot


class FoodDataTests(unittest.TestCase):
    def setUp(self):self.data=food_data();self.items=game_data()
    def food(self,name):return self.data.get(self.items.item_id(name))
    def test_native_defaults_and_absolute_saturation_are_preserved(self):
        self.assertEqual(self.data.metadata['count'],43);self.assertEqual(self.data.metadata['food_count'],40)
        apple=self.food('apple');self.assertEqual((apple.nutrition,apple.ticks,apple.always_edible),(4,32,False))
        self.assertAlmostEqual(apple.saturation,2.4,places=6)
        self.assertEqual(self.food('dried_kelp').ticks,16);self.assertEqual(self.food('honey_bottle').ticks,40)
        self.assertTrue(self.food('golden_apple').always_edible);self.assertTrue(self.food('honey_bottle').drink)
        self.assertIsNone(self.food('cod_bucket'));self.assertIsNone(self.food('stone'))
        self.assertIsNone(self.data.get(-1));self.assertIsNone(self.data.get(99999))
    def test_remainders_cooldown_and_default_effect_programs(self):
        for name,remainder in (('milk_bucket','bucket'),('honey_bottle','glass_bottle'),('mushroom_stew','bowl'),('potion','glass_bottle')):
            self.assertEqual(self.food(name).remainder,self.items.item_id(remainder))
        self.assertEqual(self.food('chorus_fruit').cooldown,20)
        self.assertTrue(self.food('rotten_flesh').effects);self.assertFalse(self.food('apple').effects)
        self.assertEqual(len(self.data.records),774);self.assertEqual(len(self.data.programs),182)
        for name in self.data.metadata['names']:self.assertEqual(self.food(name).item_id,self.items.item_id(name))
    def test_effect_packets_match_independent_exact_target_fixtures(self):
        reference=json.loads((Path(__file__).parent/'data/food_wire.json').read_text(encoding='utf-8'))
        self.assertEqual(reference['protocol_sha256'],'0bb4f020fa45cc6629748f09546ec2bfd645f1843cccac9da2cab9d0539ab7e3')
        for case in reference['cases']:
            cls=getattr(effects,case['class']);self.assertEqual(cls.ID,case['id'])
            writer=PacketWriter();cls(**case['args']).write(writer);self.assertEqual(writer.getvalue().hex(),case['hex'])
    def test_ominous_amplifier_component_is_validated_at_the_inventory_boundary(self):
        identity=self.items.item_id('ominous_bottle');item=ItemStack(identity).with_ominous_amplifier(4)
        self.assertTrue(self.items.valid_item(item));self.assertEqual(item.ominous_amplifier,4)
        raw=PacketWriter().write_varint(1).write_varint(identity).write_varint(1).write_varint(0).write_varint(63).write_varint(1).write_byte(4).getvalue()
        self.assertEqual(read_untrusted_slot(PacketReader(raw)),item)
        with self.assertRaises(ProtocolError):read_untrusted_slot(PacketReader(raw[:-1]+b'\x05'))
        self.assertFalse(self.items.valid_item(ItemStack(self.items.item_id('apple'),1,item.components)))
        self.assertFalse(self.items.valid_item(ItemStack(identity,1,((63,b'\x04\x00'),))))
