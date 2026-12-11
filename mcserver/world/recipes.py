"""Shared encoded recipes, indexed by anchor item. No per-recipe object cache."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import struct
from ..game_data import game_data
from ..protocol.buffer import PacketReader
from ..protocol.packets.gameplay import ItemStack


class _Bank:
    __slots__=('raw','base','count')
    def __init__(self,path,count):self.raw=path.read_bytes();self.base=(count+1)*4;self.count=count
    def bounds(self,index):
        if type(index) is not int or not 0<=index<self.count:raise ValueError('invalid recipe data index')
        lo,hi=struct.unpack_from('<II',self.raw,index*4);return self.base+lo,self.base+hi
    def get(self,index):
        lo,hi=self.bounds(index);return self.raw[lo:hi]


@dataclass(frozen=True,slots=True)
class Recipe:
    index:int
    width:int
    height:int
    count:int
    result:ItemStack
    tokens:tuple


@dataclass(frozen=True,slots=True)
class CraftMatch:
    recipe:Recipe
    slots:tuple


class RecipeData:
    __slots__=('metadata','records','ingredients','candidates','patches','displays','book','names','items','remainders')
    def __init__(self):
        root=Path(__file__).parents[1]/'data';self.metadata=json.loads((root/'crafting.json').read_text(encoding='utf-8'))
        if self.metadata['format']!=1:raise ValueError('unsupported crafting format')
        n=self.metadata['recipes'];self.records=(root/'crafting_recipes.bin').read_bytes()
        self.ingredients=_Bank(root/'crafting_ingredients.bin',self.metadata['ingredient_groups'])
        self.candidates=_Bank(root/'crafting_candidates.bin',self.metadata['items'])
        self.patches=_Bank(root/'crafting_patches.bin',n);self.displays=_Bank(root/'crafting_displays.bin',n)
        self.book=_Bank(root/'crafting_book.bin',self.metadata['book_batches']);self.names=None
        raw=(root/'crafting_remainders.bin').read_bytes();self.remainders=dict(struct.iter_unpack('<HH',raw));self.items=game_data()
    def name(self,index):
        if self.names is None:self.names=_Bank(Path(__file__).parents[1]/'data/crafting_names.bin',self.metadata['recipes'])
        return 'minecraft:'+self.names.get(index).decode('utf-8')
    def by_name(self,name):
        if not isinstance(name,str):raise ValueError('invalid recipe name')
        value=name.removeprefix('minecraft:').encode();lo,hi=0,self.metadata['recipes']
        if self.names is None:self.name(0)
        while lo<hi:
            mid=(lo+hi)//2;other=self.names.get(mid)
            if other<value:lo=mid+1
            elif other>value:hi=mid
            else:return self.recipe(mid)
        raise ValueError('unknown recipe name')
    def recipe(self,index):
        if type(index) is not int or not 0<=index<self.metadata['recipes']:raise ValueError('invalid recipe ID')
        kind,w,h,n,item,count,*tokens=struct.unpack_from('<BBBBHB9H',self.records,index*25)
        result=ItemStack(item,count);patch=self.patches.get(index)
        if patch!=b'\0\0':
            r=PacketReader(patch);added,removed=r.read_varint(),r.read_varint()
            if removed:raise ValueError('unsupported recipe component removal')
            for _ in range(added):
                if r.read_varint()!=53:raise ValueError('unsupported recipe result patch')
                result=result.with_stew_effects(tuple((r.read_varint(),r.read_varint()) for _ in range(r.read_varint())))
            if r.remaining():raise ValueError('trailing recipe patch data')
        return Recipe(index,w,h,n,result,tuple(tokens[:w*h if kind else n]))
    def accepts(self,token,item_id):
        if token==0:return item_id==0
        lo,end=self.ingredients.bounds(token);n=struct.unpack_from('<H',self.ingredients.raw,lo)[0];lo+=2;left,right=0,n
        while left<right:
            mid=(left+right)//2;value=struct.unpack_from('<H',self.ingredients.raw,lo+mid*2)[0]
            if value<item_id:left=mid+1
            elif value>item_id:right=mid
            else:return True
        return False
    def options(self,token):
        lo,hi=self.ingredients.bounds(token);n=struct.unpack_from('<H',self.ingredients.raw,lo)[0]
        return struct.unpack_from('<'+'H'*n,self.ingredients.raw,lo+2)
    def match_recipe(self,recipe,grid,width):
        if width not in (2,3) or len(grid)!=width*width:raise ValueError('invalid crafting grid')
        occupied=tuple(i for i,item in enumerate(grid) if item is not None)
        if len(occupied)!=recipe.count:return None
        if recipe.width:
            x0=min(i%width for i in occupied);x1=max(i%width for i in occupied)
            y0=min(i//width for i in occupied);y1=max(i//width for i in occupied)
            if (x1-x0+1,y1-y0+1)!=(recipe.width,recipe.height):return None
            for mirrored in (False,True):
                ok=True
                for y in range(recipe.height):
                    for x in range(recipe.width):
                        item=grid[(y+y0)*width+x+x0];column=recipe.width-1-x if mirrored else x
                        if not self.accepts(recipe.tokens[y*recipe.width+column],item.item_id if item else 0):ok=False;break
                    if not ok:break
                if ok:return CraftMatch(recipe,occupied)
            return None
        # Bounded bipartite matching avoids greedy ambiguity with overlapping tags.
        edges=[tuple(j for j,token in enumerate(recipe.tokens) if self.accepts(token,grid[i].item_id)) for i in occupied]
        assigned=[-1]*len(occupied)
        def visit(index,seen):
            for target in edges[index]:
                if target in seen:continue
                seen.add(target)
                if assigned[target]<0 or visit(assigned[target],seen):assigned[target]=index;return True
            return False
        if all(visit(i,set()) for i in sorted(range(len(occupied)),key=lambda i:len(edges[i]))):return CraftMatch(recipe,occupied)
        return None
    def match(self,grid,width,*,map_zoom_allocator=None):
        if width not in (2,3) or len(grid)!=width*width:raise ValueError('invalid crafting grid')
        candidates=set()
        for item in grid:
            if item is None:continue
            lo,hi=self.candidates.bounds(item.item_id)
            for pos in range(lo,hi,2):candidates.add(struct.unpack_from('<H',self.candidates.raw,pos)[0])
        for index in sorted(candidates):
            recipe=self.recipe(index);match=self.match_recipe(recipe,grid,width)
            if match is not None:return match
        from .special_recipes import match_special
        return match_special(self,grid,width,map_zoom_allocator=map_zoom_allocator)
    def consume(self,grid,match):
        after=list(grid);overflow=[];keep=getattr(match,'keep_slots',())
        for slot in match.slots:
            if slot in keep:continue
            item=after[slot];after[slot]=item.with_count(item.count-1) if item.count>1 else None
            remainder=self.remainders.get(item.item_id)
            if remainder is not None:
                result=ItemStack(remainder)
                if after[slot] is None:after[slot]=result
                elif result.same_item(after[slot]) and after[slot].count<self.items.item_stacks[remainder]:after[slot]=after[slot].with_count(after[slot].count+1)
                else:overflow.append(result)
        return after,overflow


@lru_cache(maxsize=1)
def recipe_data():return RecipeData()
