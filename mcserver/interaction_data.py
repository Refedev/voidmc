"""Shared 26.1 block schemas and packed collision arrays, loaded only on demand."""
from array import array
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import sys


@dataclass(frozen=True,slots=True)
class BlockType:
    name:str
    minimum:int
    maximum:int
    default:int
    schema:tuple

    def properties(self,state):
        if not self.minimum<=state<=self.maximum:raise ValueError('state is not in this block type')
        offset=state-self.minimum
        return {name:values[(offset//stride)%len(values)] for name,values,stride in self.schema}

    def state(self,base=None,**updates):
        state=self.default if base is None else base
        if not self.minimum<=state<=self.maximum:raise ValueError('state is not in this block type')
        offset=state-self.minimum
        remaining=set(updates)
        for name,values,stride in self.schema:
            if name not in updates:continue
            value=updates[name]
            if type(value) is not type(values[0]):raise ValueError('invalid property value type: '+name)
            try:index=values.index(value)
            except ValueError:raise ValueError('invalid property value: '+name) from None
            offset+=(index-(offset//stride)%len(values))*stride
            remaining.remove(name)
        if remaining:raise ValueError('unknown properties: '+', '.join(sorted(remaining)))
        return self.minimum+offset

    def has(self,name):
        return any(prop==name for prop,_,_ in self.schema)


class InteractionData:
    __slots__=('blocks','by_name','state_blocks','state_shapes','shape_offsets','shape_boxes','shape_support','items')

    def __init__(self):
        root=Path(__file__).parent/'data'
        data=json.loads((root/'interactions.json').read_text(encoding='utf-8'))
        schemas=[]
        for raw in data['schemas']:
            stride=1;schema=[]
            for name,values in reversed(raw):
                schema.append((name,tuple(values),stride));stride*=len(values)
            schemas.append(tuple(reversed(schema)))
        self.blocks=tuple(BlockType(name,lo,hi,default,schemas[schema]) for name,lo,hi,default,schema in data['blocks'])
        self.by_name={block.name:block for block in self.blocks}
        self.items=data['items']
        def read(name,kind):
            values=array(kind);values.frombytes((root/(name+'.bin')).read_bytes())
            if sys.byteorder!='little':values.byteswap()
            return values
        self.state_blocks=read('state_blocks','H');self.state_shapes=read('state_shapes','H')
        self.shape_offsets=read('shape_offsets','I');self.shape_boxes=read('shape_boxes','f')
        self.shape_support=(root/'shape_support.bin').read_bytes()

    def block(self,state):
        if type(state) is not int or not 0<=state<len(self.state_blocks):raise ValueError('invalid state')
        return self.blocks[self.state_blocks[state]]

    def properties(self,state):return self.block(state).properties(state)

    def with_properties(self,state,**updates):return self.block(state).state(state,**updates)

    def supports(self,state,face):
        return bool(self.shape_support[self.state_shapes[state]]&(1<<face))

    def full_cube(self,state):
        return self.shape_support[self.state_shapes[state]]==63

    def boxes(self,state):
        shape=self.state_shapes[state]
        start,end=self.shape_offsets[shape],self.shape_offsets[shape+1]
        data=self.shape_boxes
        for offset in range(start,end,6):
            yield tuple(data[offset+i] for i in range(6))

    def intersects(self,state,pos,body):
        x,y,z=pos
        a,b,c,d,e,f=body
        for x0,y0,z0,x1,y1,z1 in self.boxes(state):
            if x+x0<d-1e-7 and x+x1>a+1e-7 and y+y0<e-1e-7 and y+y1>b+1e-7 and z+z0<f-1e-7 and z+z1>c+1e-7:
                return True
        return False


@lru_cache(maxsize=1)
def interaction_data():return InteractionData()
