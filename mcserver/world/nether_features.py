"""Small, local decorative shapes shared by chunk builds and scalar reads."""
from dataclasses import dataclass


WASTES, VALLEY, CRIMSON, WARPED, DELTAS = range(5)


@dataclass(frozen=True, slots=True)
class Decoration:
    x: int
    z: int
    y: int
    kind: str
    height: int
    roll: int

    def spans(self,x,z,codes):
        """Describe half-open vertical spans in one column of the shape."""
        dx,dz = x-self.x,z-self.z
        sx,sz = abs(dx),abs(dz)
        y, kind = self.y,self.kind
        if kind == 'lava':
            if sx+sz == 0:
                yield y-self.height+1,y,codes['falling_lava']
                yield y,y+1,codes['lava']
        elif kind == 'glowstone':
            distance = sx+sz
            if distance <= 2:
                depth = self.height-distance
                if depth:
                    yield y-depth+1,y+1,codes['glowstone']
        elif kind == 'basalt':
            distance = max(sx,sz)
            if distance <= 2 and sx+sz <= 3:
                step = (self.roll>>(14+(dx-dz)%5))&1
                height = self.height - 3*distance + step
                if height > 0:
                    yield y+1,y+2,codes['blackstone']
                    yield y+2,y+1+height,codes['basalt']
        elif kind == 'fossil':
            turned = bool(self.roll&16)
            along,across = (sz,sx) if turned else (sx,sz)
            if along <= 3 and across == 0:
                yield y+3,y+4,codes['bone_z' if turned else 'bone_x']
            elif along in (0,2) and across in (1,2):
                if across == 1:
                    yield y+3,y+4,codes['bone_x' if turned else 'bone_z']
                else:
                    yield y+1,y+4,codes['bone_block']
        else:
            yield from self._fungus(dx,dz,sx,sz,codes)

    def _fungus(self,dx,dz,sx,sz,codes):
        y,tip = self.y,self.y+self.height
        crimson = self.kind == 'crimson'
        surface = codes['nether_wart_block' if crimson else 'warped_wart_block']
        if not (sx<=3 and sz<=3 and sx+sz<=4):
            return
        if crimson and sx+sz in (3,4) and (dx*13+dz*7+self.roll)&3 == 0:
            length = 1 + ((self.roll>>(12+(dx+dz)%5))&3)
            layer = tip-1-length
            yield layer,layer+1,codes['weeping_vines']
            yield layer+1,tip-1,codes['weeping_vines_plant']
        if sx<=2 and sz<=2 and sx+sz<=3:
            bottom = tip-2
            if sx+sz==1 and (dx+dz+self.roll)&1:
                yield bottom,bottom+1,codes['shroomlight']
                bottom += 1
            yield bottom,tip+1,surface
        else:
            yield tip-1,tip,surface
        if sx<=1 and sz<=1:
            yield tip+1,tip+2,surface
        if sx+sz == 0:
            yield y+1,tip,codes['crimson_stem' if crimson else 'warped_stem']
