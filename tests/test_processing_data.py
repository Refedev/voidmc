import json
from pathlib import Path
import random
import struct
import unittest

from mcserver.protocol.buffer import PacketWriter
from mcserver.protocol.packets.processing import WindowProperty
from mcserver.world.processing import processing_data
from mcserver.world.cooking import CookingState,can_cook,quiet_span,step

REFERENCE=json.loads((Path(__file__).parent/'data/processing_reference.json').read_bytes())


class _ProcessingFixture:
    def setUp(self):self.data=processing_data();self.items=self.data.items
    def item(self,name,count=1):
        from mcserver.protocol.packets.gameplay import ItemStack
        return ItemStack(self.items.item_id(name),count)


class ProcessingDataTests(_ProcessingFixture,unittest.TestCase):
    def test_every_native_cooking_recipe_matches_its_reference_ingredients(self):
        self.assertEqual(self.data.metadata['recipes'],107)
        self.assertEqual(self.data.metadata['recipe_types'],{'smelting':73,'blasting':25,'smoking':9})
        for row in REFERENCE['recipes']:
            recipe=self.data.by_name(row['name'])
            self.assertEqual(self.data.options(recipe),tuple(row['input']))
            self.assertEqual((recipe.result.item_id,recipe.result.count),tuple(row['output']))
            self.assertEqual(recipe.ticks,row['ticks']);self.assertEqual(struct.pack('>f',recipe.experience).hex(),row['experience_float_hex'])
            for identity in row['input']:self.assertEqual(self.data.find(row['kind'],identity),recipe)
    def test_native_fuel_values_nonflammable_exclusion_and_fast_station_ratio(self):
        for name,duration in REFERENCE['native_fuel_cases'].items():
            self.assertEqual(self.data.fuel(self.item(name)),duration,name)
            self.assertEqual(self.data.fuel(self.item(name),'blast_furnace'),duration//2,name)
            self.assertEqual(self.data.fuel(self.item(name),'smoker'),duration//2,name)
        self.assertEqual(self.data.metadata['fuel_items'],280)
        self.assertIsNone(self.data.find('smoker',self.item('raw_iron')))
        self.assertIsNone(self.data.find('blast_furnace',self.item('potato')))
    def test_native_menu_ids_and_property_wire_are_independent_of_window_state_id(self):
        self.assertEqual(self.data.metadata['menus'],{'furnace':14,'blast_furnace':10,'smoker':22})
        self.assertEqual(WindowProperty.ID,REFERENCE['window_property_id'])
        for row in REFERENCE['window_properties']:
            writer=PacketWriter();WindowProperty(row['window'],row['property'],row['value']).write(writer)
            self.assertEqual(writer.getvalue().hex(),row['hex'])
    def test_compact_tables_do_not_keep_native_provenance_object_trees(self):
        self.assertEqual(len(self.data.records),107*12)
        self.assertEqual(len(self.data.fuels),1506*2);self.assertEqual(len(self.data.candidates),3*1506*2)
        self.assertNotIn('sources',self.data.metadata);self.assertNotIn('fuel_rules',self.data.metadata)


class CookingArithmeticTests(_ProcessingFixture,unittest.TestCase):
    def simulate(self,state,recipe,ticks,kind=0):
        events=[]
        while ticks:
            fuel=self.data.fuel(state.items[1],kind)
            count=quiet_span(state,recipe,fuel,ticks,self.data)
            if count:ticks-=count;continue
            events.append(step(state,recipe,fuel,self.data));ticks-=1
            recipe=self.data.find(kind,state.items[0])
        return events
    def test_fuel_and_input_are_spent_at_native_boundaries(self):
        recipe=self.data.find('furnace',self.item('raw_iron'))
        state=CookingState([self.item('raw_iron',2),self.item('coal'),None],total=recipe.ticks)
        self.simulate(state,recipe,199);self.assertIsNone(state.items[2])
        self.assertEqual((state.burn,state.progress),(1402,199));self.assertIsNone(state.items[1])
        self.simulate(state,recipe,1);self.assertEqual(state.items[2],self.item('iron_ingot'))
        self.assertEqual(state.items[0],self.item('raw_iron'));self.assertEqual(state.progress,0)
    def test_burning_fuel_continues_when_output_is_full_and_progress_resets(self):
        recipe=self.data.find('furnace',self.item('raw_iron'))
        state=CookingState([self.item('raw_iron'),self.item('coal'),self.item('iron_ingot',64)],burn=100,progress=50,total=200)
        self.assertFalse(can_cook(state,recipe,self.data));self.simulate(state,recipe,25)
        self.assertEqual((state.burn,state.progress,state.items[1].count),(75,0,1))
    def test_cold_partial_cook_decays_two_per_tick_but_does_not_consume_invalid_fuel(self):
        recipe=self.data.find('furnace',self.item('raw_iron'))
        state=CookingState([self.item('raw_iron'),None,None],progress=90,total=200)
        self.simulate(state,recipe,10);self.assertEqual(state.progress,70)
        state.items[1]=self.item('bucket');self.simulate(state,recipe,1)
        self.assertEqual(state.progress,0);self.assertEqual(state.items[1],self.item('bucket'))
    def test_lava_remainder_and_wet_sponge_fill_the_empty_fuel_bucket(self):
        recipe=self.data.find('furnace',self.item('wet_sponge'))
        state=CookingState([self.item('wet_sponge'),self.item('lava_bucket'),None],total=recipe.ticks)
        self.simulate(state,recipe,200)
        self.assertEqual(state.items,[None,self.item('water_bucket'),self.item('sponge')])
        self.assertEqual(state.burn,19801)
    def test_refuel_and_recipe_completion_may_share_a_tick(self):
        recipe=self.data.find('blast_furnace',self.item('raw_iron'))
        state=CookingState([self.item('raw_iron'),self.item('white_carpet',2),None],burn=1,progress=99,total=100)
        self.assertEqual(step(state,recipe,33,self.data),(True,True))
        self.assertEqual((state.burn,state.progress,state.items[1].count),(33,0,1))
        self.assertEqual(state.items[2],self.item('iron_ingot'))
    def test_cancelled_smelt_keeps_ingredient_but_still_spends_burn_time(self):
        recipe=self.data.find('furnace',self.item('raw_iron'))
        state=CookingState([self.item('raw_iron'),None,None],burn=100,progress=199,total=200)
        self.assertEqual(step(state,recipe,0,self.data,smelt=False),(False,False))
        self.assertEqual((state.burn,state.progress),(99,0));self.assertIsNone(state.items[2])
        self.assertEqual(state.items[0],self.item('raw_iron'))
    def test_coalesced_ticks_equal_literal_steps_across_random_native_cooking_states(self):
        rng=random.Random(28)
        for _ in range(160):
            kind=rng.randrange(3);name='potato' if kind==2 else 'raw_iron';recipe=self.data.find(kind,self.item(name))
            power=self.item(rng.choice(('coal','bamboo','white_carpet','lava_bucket')),1)
            state=CookingState([self.item(name,rng.randrange(1,5)),power,None],burn=rng.randrange(0,120),progress=rng.randrange(recipe.ticks),total=recipe.ticks)
            expected=state.copy();ticks=rng.randrange(1,1200)
            for index in range(ticks):
                current=self.data.find(kind,expected.items[0]);step(expected,current,self.data.fuel(expected.items[1],kind),self.data)
            self.simulate(state,recipe,ticks,kind)
            self.assertEqual(state,expected)
