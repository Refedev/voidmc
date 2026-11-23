"""Independent 26.1 cooking display/property reader for wire and TCP tests."""
import struct
from crafting_wire import Reader as CraftingReader


class Reader(CraftingReader):
    def slot(self,depth=0):
        if self.data[self.at]==1:self.at+=1;return ('fuel',)
        return super().slot(depth)
    def display(self):
        if self.data[self.at]!=2:return super().display()
        self.at+=1
        result={'kind':2,'input':self.slot(),'fuel':self.slot(),'result':self.slot(),'station':self.slot(),'ticks':self.vi()}
        result['experience']=struct.unpack_from('>f',self.data,self.at)[0];self.at+=4
        return result
    def properties(self):
        sets={}
        for _ in range(self.count(64)):
            name=self.string();count=self.count(2048)
            sets[name]=tuple(self.vi() for _ in range(count))
        if self.count()!=0 or self.at!=len(self.data):raise ValueError('unexpected stonecutter data')
        return sets
    def progress(self):
        window=self.vi();prop,value=struct.unpack_from('>hh',self.data,self.at);self.at+=4
        if self.at!=len(self.data):raise ValueError('trailing property bytes')
        return window,prop,value
