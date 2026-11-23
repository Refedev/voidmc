"""Compact default 26.1 consumables, loaded only by optional use policies."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import struct

_RECORD=struct.Struct('>HBBfHHHHH')


@dataclass(frozen=True,slots=True)
class Consumable:
    item_id:int
    nutrition:int
    flags:int
    saturation:float
    ticks:int
    remainder:int
    cooldown:int
    effects:bytes
    @property
    def food(self):return bool(self.flags&1)
    @property
    def always_edible(self):return bool(self.flags&2)
    @property
    def drink(self):return bool(self.flags&4)


class FoodData:
    __slots__=('records','programs','metadata')
    def __init__(self):
        root=Path(__file__).parents[1]/'data'
        self.records=(root/'consumables.bin').read_bytes();self.programs=(root/'consume_effects.bin').read_bytes()
        self.metadata=json.loads((root/'consumables.json').read_text(encoding='utf-8'))
        if self.metadata['format']!=1 or len(self.records)!=self.metadata['count']*_RECORD.size:raise ValueError('invalid consumable data')
    def get(self,item_id):
        if type(item_id) is not int or item_id<0:return None
        low,high=0,self.metadata['count']
        while low<high:
            middle=(low+high)//2;identity=struct.unpack_from('>H',self.records,middle*_RECORD.size)[0]
            if identity<item_id:low=middle+1
            else:high=middle
        if low==self.metadata['count']:return None
        values=_RECORD.unpack_from(self.records,low*_RECORD.size)
        if values[0]!=item_id:return None
        return Consumable(*values[:7],self.programs[values[7]:values[7]+values[8]])


@lru_cache(maxsize=1)
def food_data():return FoodData()
