"""Immutable64-entry biome sections: scalar or palette + byte indices."""
from dataclasses import dataclass
import sys
from ..protocol.buffer import PacketReader,PacketWriter,ProtocolError


@dataclass(frozen=True,slots=True,init=False)
class BiomeSection:
    palette:tuple
    indices:object
    def __init__(self,values):
        if type(values) is int:
            if not 0<=values<=65535:raise ValueError('invalid biome ID')
            palette=(values,);indices=None
        else:
            try:values=tuple(values)
            except TypeError:raise ValueError('expected biome ID or64 cells') from None
            if len(values)!=64 or any(type(v) is not int or not 0<=v<=65535 for v in values):raise ValueError('expected64 biome IDs')
            mapping={value:i for i,value in enumerate(dict.fromkeys(values))};palette=tuple(mapping)
            indices=bytes(mapping[value] for value in values) if len(palette)>1 else None
        object.__setattr__(self,'palette',palette);object.__setattr__(self,'indices',indices)
    def __deepcopy__(self,memo):return self
    @property
    def byte_size(self):return sys.getsizeof(self)+sys.getsizeof(self.palette)+sum(sys.getsizeof(v) for v in self.palette)+(sys.getsizeof(self.indices) if self.indices else 0)
    def value(self,index):
        if type(index) is not int or not 0<=index<64:raise ValueError('biome cell outside section')
        return self.palette[self.indices[index]] if self.indices is not None else self.palette[0]
    def with_value(self,index,value):
        if type(value) is not int or not 0<=value<=65535:raise ValueError('invalid biome ID')
        if self.value(index)==value:return self
        cells=[self.value(i) for i in range(64)];cells[index]=value;return BiomeSection(cells)
    def encode(self,count):
        if type(count) is not int or not 1<=count<=65536 or any(value>=count for value in self.palette):raise ValueError('biome ID outside registry')
        w=PacketWriter()
        if len(self.palette)==1:return w.write_ubyte(0).write_varint(self.palette[0]).getvalue()
        indirect=len(self.palette)<=8;bits=max(1,(len(self.palette)-1).bit_length()) if indirect else max(1,(count-1).bit_length())
        w.write_ubyte(bits)
        if indirect:
            w.write_varint(len(self.palette))
            for value in self.palette:w.write_varint(value)
        per_long=64//bits
        for start in range(0,64,per_long):
            word=0
            for index in range(start,min(64,start+per_long)):
                value=self.indices[index] if indirect else self.value(index);word|=value<<((index-start)*bits)
            w.write_ulong(word)
        return w.getvalue()
    @classmethod
    def decode(cls,raw,count=None):
        if count is not None and (type(count) is not int or not 1<=count<=65536):
            raise ValueError('invalid biome registry size')
        r=PacketReader(raw);bits=r.read_ubyte()
        if not bits:
            try:result=cls(r.read_varint())
            except ValueError:raise ProtocolError('invalid biome ID') from None
        else:
            if not 1<=bits<=16 or (count is not None and bits>3 and bits!=max(1,(count-1).bit_length())):raise ProtocolError('invalid biome palette width')
            palette=None
            if bits<=3:
                length=r.read_varint()
                if not 1<=length<=1<<bits:raise ProtocolError('invalid biome palette length')
                palette=[r.read_varint() for _ in range(length)]
                limit=65536 if count is None else count
                if any(not 0<=value<limit for value in palette):raise ProtocolError('biome ID outside registry')
            values=[];per_long=64//bits;mask=(1<<bits)-1
            while len(values)<64:
                word=r.read_long()
                for j in range(min(per_long,64-len(values))):
                    index=(word>>(j*bits))&mask
                    if palette is not None and index>=len(palette):raise ProtocolError('biome palette index outside bounds')
                    values.append(palette[index] if palette is not None else index)
            try:result=cls(values)
            except ValueError:raise ProtocolError('invalid biome ID') from None
        if r.remaining() or (count is not None and any(value>=count for value in result.palette)):raise ProtocolError('invalid biome container')
        return result
