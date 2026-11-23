"""Independent bounded parser of the checked 26.1 recipe display schema.

No mcserver import. Used by wire/TCP tests, not by the server implementation.
"""
class Reader:
    def __init__(self,data):self.data=data;self.at=0
    def vi(self):
        value=0
        for shift in range(0,35,7):
            byte=self.byte();value|=(byte&127)<<shift
            if byte<128:return value
        raise ValueError('overlong fixture varint')
    def byte(self):
        if self.at>=len(self.data):raise ValueError('short fixture')
        value=self.data[self.at];self.at+=1;return value
    def count(self,limit=4096):
        value=self.vi()
        if value>limit:raise ValueError('fixture array limit')
        return value
    def string(self):
        size=self.count();start=self.at;self.at+=size
        if self.at>len(self.data):raise ValueError('short fixture string')
        return self.data[start:self.at].decode('utf-8')
    def stack_template(self):
        item,count,added,removed=self.vi(),self.vi(),self.count(3),self.count(3);components={}
        for _ in range(added):
            kind=self.vi()
            if kind!=53:raise ValueError('unexpected recipe fixture component')
            components[kind]=tuple((self.vi(),self.vi()) for _ in range(self.count(32)))
        if removed:raise ValueError('unexpected recipe fixture removal')
        return item,count,components
    def slot(self,depth=0):
        if depth>8:raise ValueError('fixture nesting limit')
        kind=self.vi()
        if kind==0:return ('empty',)
        if kind==4:return ('item',self.vi())
        if kind==5:return ('stack',*self.stack_template())
        if kind==6:return ('tag',self.string())
        if kind==9:return ('remainder',self.slot(depth+1),self.slot(depth+1))
        if kind==10:return ('composite',tuple(self.slot(depth+1) for _ in range(self.count(2048))))
        raise ValueError('unexpected recipe fixture slot kind')
    def display(self):
        kind=self.vi()
        if kind not in (0,1):raise ValueError('unexpected recipe fixture display')
        size=(self.vi(),self.vi()) if kind==1 else (0,0)
        ingredients=tuple(self.slot() for _ in range(self.count(9)))
        result=self.slot();station=self.slot()
        return {'kind':kind,'size':size,'ingredients':ingredients,'result':result,'station':station}
    def book(self):
        entries=[]
        for _ in range(self.count(128)):
            index=self.vi();display=self.display();group=self.vi();category=self.vi();requirements=None
            if self.byte():
                requirements=[]
                for _ in range(self.count(9)):
                    count=self.vi()
                    requirements.append(('tag',self.string()) if count==0 else tuple(self.vi() for _ in range(count-1)))
            flags=self.byte();entries.append({'index':index,'display':display,'group':None if not group else group-1,
                'category':category,'requirements':requirements,'flags':flags})
        replace=self.byte()
        if replace>1 or self.at!=len(self.data):raise ValueError('invalid recipe fixture tail')
        return entries,bool(replace)
