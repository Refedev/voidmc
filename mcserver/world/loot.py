"""Encoded block loot for canonical tools. No persistent per-table object tree."""
from functools import lru_cache
import json
import math
from pathlib import Path
import struct
from ..interaction_data import interaction_data
from ..game_data import game_data
from ..protocol.packets.gameplay import ItemStack
from .experience import f32


class UnsupportedLoot(ValueError):pass


class BlockLoot:
    __slots__=('programs','index','data','items','metadata')
    def __init__(self):
        root=Path(__file__).parents[1]/'data'
        self.programs=(root/'block_loot.bin').read_bytes();self.index=(root/'block_loot_index.bin').read_bytes()
        self.metadata=json.loads((root/'survival.json').read_text(encoding='utf-8'))
        if self.metadata['loot_format'] not in (1,2):raise ValueError('unsupported block loot format')
        self.data=interaction_data();self.items=game_data()
    def roll(self,state,item,position,read_original,rng,*,ore_enchantments=None,explosion_radius=None):
        if explosion_radius is not None and (not math.isfinite(explosion_radius) or explosion_radius<=0):
            raise ValueError('positive finite explosion radius required')
        if item and item.components:
            from .ores import ore_loot, ore_tables
            name = self.data.block(state).name
            enchantments = item.enchantments if name == 'ender_chest' or name in ore_tables() else ()
            if enchantments:
                if ore_enchantments is None:
                    from ..enchantments import landing_data
                    registry = landing_data()['enchantment_registry']
                    ore_enchantments = (registry.index('minecraft:silk_touch'),registry.index('minecraft:fortune'))
                if name == 'ender_chest':
                    if any(kind == ore_enchantments[0] and level >= 1 for kind, level in enchantments):
                        return (ItemStack(self.items.item_id(name)),)
                else:
                    return ore_loot(name,item,self.items,*ore_enchantments,rng)
        kind=self.data.state_blocks[state];offset,length=struct.unpack_from('<II',self.index,kind*8)
        reader=_Roll(self,position,read_original,rng,state,item.item_id if item else 0,
                     None if explosion_radius is None else f32(1/explosion_radius))
        result,end=reader.table(offset)
        if end!=offset+length:raise ValueError('corrupt loot program')
        output=[]
        for stack in result:
            count=stack.count
            while count>0:
                size=min(count,self.items.item_stacks[stack.item_id]);count-=size;output.append(stack.with_count(size))
                if len(output)>128:raise ValueError('loot stack limit exceeded')
        return tuple(output)


class _Roll:
    __slots__=('owner','data','position','read','rng','state','tool','blast_chance')
    def __init__(self,owner,position,read,rng,state,tool,blast_chance):
        self.owner,self.data,self.position,self.read,self.rng,self.state,self.tool=owner,owner.programs,position,read,rng,state,tool
        self.blast_chance=blast_chance
    def end(self,pos):return pos+2+struct.unpack_from('<H',self.data,pos)[0]
    def condition(self,pos,state=None,location=None):
        state=self.state if state is None else state;location=self.position if location is None else location
        end=self.end(pos);pos+=2;op=self.data[pos];pos+=1
        if op<2:return bool(op),end
        if op in (2,3):
            count=self.data[pos];pos+=1;result=op==2
            for _ in range(count):
                if (op==2 and result) or (op==3 and not result):value,pos=self.condition(pos,state,location);result=value
                else:pos=self.end(pos)
            return result,end
        if op==4:value,_=self.condition(pos,state,location);return not value,end
        if op==5:
            count=struct.unpack_from('<H',self.data,pos)[0];pos+=2
            return any(struct.unpack_from('<H',self.data,pos+i*2)[0]==self.tool for i in range(count)),end
        if op==6:
            first,size=struct.unpack_from('<HH',self.data,pos);index=state-first
            return 0<=index<size*8 and bool(self.data[pos+4+(index>>3)]&(1<<(index&7))),end
        if op==7:return self.rng.random()<struct.unpack_from('<f',self.data,pos)[0],end
        if op==8:
            delta=struct.unpack_from('<bbb',self.data,pos);point=tuple(a+b for a,b in zip(location,delta))
            value,_=self.condition(pos+3,self.read(point),point);return value,end
        if op==9:return self.blast_chance is None or f32(self.rng.random())<=self.blast_chance,end
        raise ValueError('invalid loot condition opcode')
    def number(self,pos):
        end=self.end(pos);pos+=2;op=self.data[pos];pos+=1
        if op==10:value=math.floor(struct.unpack_from('<f',self.data,pos)[0])
        elif op==11:
            lo,hi=struct.unpack_from('<ff',self.data,pos);value=self.rng.randint(math.floor(lo),math.floor(hi))
        elif op==12:
            n,p=struct.unpack_from('<ff',self.data,pos);value=sum(self.rng.random()<p for _ in range(math.floor(n)))
        else:raise ValueError('invalid loot number opcode')
        return value,end
    def functions_end(self,pos):
        count=self.data[pos];pos+=1
        for _ in range(count):pos=self.end(pos)
        return pos
    def functions(self,pos,stack):
        count=self.data[pos];pos+=1
        for _ in range(count):
            end=self.end(pos);at=pos+2;op=self.data[at]
            if op==24 and self.blast_chance is None:
                pos=end;continue
            condition,at=self.condition(at+1)
            if condition:
                if op==20:
                    add=self.data[at];value,_=self.number(at+1);stack=stack.with_count(value+(stack.count if add else 0))
                elif op==21:
                    lo,hi=struct.unpack_from('<ff',self.data,at);stack=stack.with_count(max(math.ceil(lo),min(math.floor(hi),stack.count)))
                elif op==22:
                    n,p=struct.unpack_from('<Bf',self.data,at);stack=stack.with_count(stack.count+sum(self.rng.random()<p for _ in range(n)))
                elif op==23:
                    properties=self.owner.data.properties(self.state);updates={};n=self.data[at];at+=1
                    for _ in range(n):
                        size=self.data[at];at+=1;key=self.data[at:at+size].decode('utf-8');at+=size
                        value=properties[key];updates[key]=str(value).lower()
                    stack=stack.with_block_state({**stack.block_state,**updates})
                elif op==24:
                    count=sum(f32(self.rng.random())<=self.blast_chance for _ in range(stack.count))
                    stack=stack.with_count(count)
                else:raise ValueError('invalid loot function opcode')
            pos=end
        return stack,pos
    def entry(self,pos):
        end=self.end(pos);at=pos+2;kind=self.data[at];passed,at=self.condition(at+1)
        if not passed:return None,end
        functions=at;at=self.functions_end(at)
        if kind==40:stack=ItemStack(struct.unpack_from('<H',self.data,at)[0])
        elif kind==41:
            count=self.data[at];at+=1;stack=None
            for _ in range(count):
                stack,at=self.entry(at)
                if stack is not None:break
            if stack is None:return None,end
        elif kind==255:
            size=self.data[at];name=self.data[at+1:at+1+size].decode('utf-8')
            raise UnsupportedLoot('dynamic loot requires an adapter: '+name)
        else:raise ValueError('invalid loot entry opcode')
        stack,_=self.functions(functions,stack);return stack,end
    def table(self,pos):
        count=self.data[pos];pos+=1;functions=pos;pos=self.functions_end(pos);output=[]
        for _ in range(count):
            rolls,pos=self.number(pos);condition_at=pos;pos=self.end(pos)
            pool_functions=pos;pos=self.functions_end(pos);entry_at=pos;pos=self.end(pos)
            passed,_=self.condition(condition_at)
            if not passed:continue
            for _ in range(rolls):
                stack,_=self.entry(entry_at)
                if stack is not None:
                    stack,_=self.functions(pool_functions,stack);stack,_=self.functions(functions,stack);output.append(stack)
        return output,pos


@lru_cache(maxsize=1)
def block_loot():return BlockLoot()
