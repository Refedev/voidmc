"""Compact shared default cooking/fuel data, loaded only by selected policies."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import struct

from ..game_data import game_data
from ..protocol.packets.gameplay import ItemStack
from .recipes import _Bank

_ROW=struct.Struct('<BHHBfH')


@dataclass(frozen=True,slots=True)
class CookingRecipe:
    index:int
    kind:int
    ingredient:int
    result:ItemStack
    experience:float
    ticks:int


class ProcessingData:
    __slots__=('metadata','records','candidates','fuels','ingredients','displays','book','properties','names','items')
    def __init__(self):
        root=Path(__file__).parents[1]/'data';metadata=json.loads((root/'processing.json').read_text(encoding='utf-8'))
        if metadata['format']!=1 or metadata['protocol']!=775:raise ValueError('invalid cooking data')
        # Provenance and the native rule expression listing stay on disk; they
        # are build evidence, not a runtime object tree for each service.
        self.metadata={key:metadata[key] for key in ('format','recipes','recipe_types','kinds','stations','menus','display_offset',
            'record_size','items','fuel_items','ingredient_groups','book_batches','bucket','lava_bucket','water_bucket','wet_sponge')}
        self.records=(root/'processing_recipes.bin').read_bytes()
        self.candidates=(root/'processing_candidates.bin').read_bytes();self.fuels=(root/'processing_fuels.bin').read_bytes()
        if len(self.records)!=metadata['recipes']*_ROW.size or len(self.candidates)!=3*metadata['items']*2:
            raise ValueError('invalid cooking table size')
        self.ingredients=_Bank(root/'processing_ingredients.bin',metadata['ingredient_groups'])
        self.displays=_Bank(root/'processing_displays.bin',metadata['recipes'])
        self.book=_Bank(root/'processing_book.bin',metadata['book_batches'])
        self.properties=(root/'processing_properties.bin').read_bytes();self.names=None;self.items=game_data()
    def kind_id(self,kind):
        if isinstance(kind,str):
            if kind in self.metadata['stations']:return self.metadata['stations'].index(kind)
            if kind in self.metadata['kinds']:return self.metadata['kinds'].index(kind)
        elif type(kind) is int and 0<=kind<3:return kind
        raise ValueError('unknown cooking station kind')
    def recipe(self,index):
        if type(index) is not int or not 0<=index<self.metadata['recipes']:raise ValueError('invalid cooking recipe ID')
        kind,ingredient,result,count,experience,ticks=_ROW.unpack_from(self.records,index*_ROW.size)
        return CookingRecipe(index,kind,ingredient,ItemStack(result,count),experience,ticks)
    def find(self,kind,item):
        kind=self.kind_id(kind)
        if item is None:return None
        identity=item.item_id if isinstance(item,ItemStack) else item
        if type(identity) is not int or not 0<=identity<self.metadata['items']:raise ValueError('invalid cooking item ID')
        index=struct.unpack_from('<H',self.candidates,(kind*self.metadata['items']+identity)*2)[0]
        return self.recipe(index-1) if index else None
    def fuel(self,item,kind=0):
        kind=self.kind_id(kind)
        if item is None:return 0
        identity=item.item_id if isinstance(item,ItemStack) else item
        if type(identity) is not int or not 0<=identity<self.metadata['items']:raise ValueError('invalid fuel item ID')
        value=struct.unpack_from('<H',self.fuels,identity*2)[0]
        return value if kind==0 else value//2
    def options(self,recipe):
        lo,hi=self.ingredients.bounds(recipe.ingredient);count=struct.unpack_from('<H',self.ingredients.raw,lo)[0]
        return struct.unpack_from('<'+'H'*count,self.ingredients.raw,lo+2)
    def name(self,index):
        if self.names is None:self.names=_Bank(Path(__file__).parents[1]/'data/processing_names.bin',self.metadata['recipes'])
        return 'minecraft:'+self.names.get(index).decode('utf-8')
    def by_name(self,name):
        value=name.removeprefix('minecraft:').encode();lo,hi=0,self.metadata['recipes']
        if self.names is None:self.name(0)
        while lo<hi:
            mid=(lo+hi)//2;found=self.names.get(mid)
            if found<value:lo=mid+1
            elif found>value:hi=mid
            else:return self.recipe(mid)
        raise ValueError('unknown cooking recipe name')


@lru_cache(maxsize=1)
def processing_data():return ProcessingData()
