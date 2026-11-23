"""Optional death loot of the default adult farm species."""
from functools import lru_cache
import json
import math
from pathlib import Path
from ..world.experience import f32
from .living_loot import LivingLootModule

@lru_cache(maxsize=1)
def animal_loot_data():
    data=json.loads((Path(__file__).parents[1]/'data/animal_loot.json').read_bytes())
    data['species']={name:tuple(map(tuple,rows)) for name,rows in data['species'].items()}
    return data

def roll_animal_loot(rng,rows,looting,smelt):
    if type(looting) is not int or not 0<=looting<=255:raise ValueError('invalid Looting level')
    drops=[]
    for name,cooked,minimum,maximum,enchanted in rows:
        count=minimum+(rng.randrange(maximum-minimum+1) if minimum!=maximum else 0)
        if enchanted and looting:
            unit=rng.randrange(1<<24)/(1<<24)
            count+=math.floor(f32(looting*unit)+.5)
        if count:drops.append((cooked if smelt and cooked else name,count))
    return drops

class AnimalLootModule(LivingLootModule):
    _attribute='_animal_loot'

    def setup(self,context):
        self.data=animal_loot_data()
        super().setup(context)

    def _eligible(self,entity):return not entity.baby and entity.kind.name in self.data['species']
    def _experience_value(self,entity):
        return self.data['xp_min']+self.rng.randrange(self.data['xp_max']-self.data['xp_min']+1)
    def _roll_items(self,entity,player_kill,looting,smelt):
        drops=roll_animal_loot(self.rng,self.data['species'][entity.kind.name],looting,smelt)
        products=getattr(self.entities,'_animal_products',None)
        if entity.kind.name=='sheep' and products is not None:
            wool=products.wool_drop(entity)
            drops=[(wool,count) if name=='white_wool' else (name,count) for name,count in drops if name!='white_wool' or wool is not None]
        return drops
