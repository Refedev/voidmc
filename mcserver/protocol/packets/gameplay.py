"""26.1 gameplay packet subset. Fields verified against minecraft-data 26.1."""
from dataclasses import dataclass
import math
import struct
from ..buffer import ProtocolError,PacketReader,PacketWriter
from ..packet import Packet, register
from ..state import State, Direction

CUSTOM_NAME_COMPONENT = 6
DYED_COLOR_COMPONENT = 44
MAP_ID_COMPONENT = 46
CHARGED_PROJECTILES_COMPONENT = 49
BUNDLE_CONTENTS_COMPONENT = 50
WRITABLE_BOOK_COMPONENT = 54
WRITTEN_BOOK_COMPONENT = 55
INSTRUMENT_COMPONENT = 61
LODESTONE_TRACKER_COMPONENT = 67
FIREWORK_EXPLOSION_COMPONENT = 68
FIREWORKS_COMPONENT = 69
BANNER_PATTERNS_COMPONENT = 72
BASE_COLOR_COMPONENT = 73
POT_DECORATIONS_COMPONENT = 74
CONTAINER_COMPONENT = 75
PAINTING_VARIANT_COMPONENT = 102
AXOLOTL_VARIANT_COMPONENT = 104

_VALID_COMPONENT_IDS = frozenset((
    3, 4, CUSTOM_NAME_COMPONENT, 13, 42,
    DYED_COLOR_COMPONENT, MAP_ID_COMPONENT, CHARGED_PROJECTILES_COMPONENT,
    BUNDLE_CONTENTS_COMPONENT, 51, 53, WRITABLE_BOOK_COMPONENT,
    WRITTEN_BOOK_COMPONENT, INSTRUMENT_COMPONENT, 63,
    LODESTONE_TRACKER_COMPONENT, FIREWORK_EXPLOSION_COMPONENT, FIREWORKS_COMPONENT,
    BANNER_PATTERNS_COMPONENT, BASE_COLOR_COMPONENT, POT_DECORATIONS_COMPONENT,
    CONTAINER_COMPONENT, 76, PAINTING_VARIANT_COMPONENT, AXOLOTL_VARIANT_COMPONENT,
))


def _decode_nbt_text(payload: bytes) -> str | None:
    if not payload or len(payload) > 1024:
        return None
    tag = payload[0]
    if tag == 8 and len(payload) >= 3:
        n = struct.unpack_from('>H', payload, 1)[0]
        if 3 + n <= len(payload):
            return payload[3:3 + n].decode('utf-8', errors='replace')
        return None
    if tag == 10:
        pos = 1
        while pos < len(payload):
            kind = payload[pos]
            pos += 1
            if kind == 0:
                break
            if pos + 2 > len(payload):
                return None
            nlen = struct.unpack_from('>H', payload, pos)[0]
            pos += 2
            if pos + nlen > len(payload):
                return None
            key = payload[pos:pos + nlen].decode('utf-8', errors='replace')
            pos += nlen
            if kind == 8:
                if pos + 2 > len(payload):
                    return None
                vlen = struct.unpack_from('>H', payload, pos)[0]
                pos += 2
                if pos + vlen > len(payload):
                    return None
                val = payload[pos:pos + vlen].decode('utf-8', errors='replace')
                pos += vlen
                if key == 'text':
                    return val
            elif kind == 1:
                pos += 1
            elif kind == 2:
                pos += 2
            elif kind in (3, 5):
                pos += 4
            elif kind in (4, 6):
                pos += 8
            else:
                return None
    return None


def read_position(r):
    value=r.read_long() & ((1 << 64)-1)
    x,z,y=value>>38,(value>>12)&0x3ffffff,value&0xfff
    return (x-(1<<26) if x&(1<<25) else x,
            y-4096 if y&2048 else y,
            z-(1<<26) if z&(1<<25) else z)


def write_position(w,pos):
    x,y,z=pos
    if not (-33554432<=x<33554432 and -33554432<=z<33554432 and -2048<=y<2048):
        raise ValueError('position outside protocol range')
    w.write_ulong(((x&0x3ffffff)<<38)|((z&0x3ffffff)<<12)|(y&0xfff))


@register(State.PLAY,Direction.CLIENTBOUND,'world_event')
@dataclass(frozen=True,slots=True)
class LevelEvent(Packet):
    effect_id: int
    location: tuple
    data: int
    global_event: bool = False

    def write(self,w):
        w.write_int(self.effect_id)
        write_position(w,self.location)
        w.write_int(self.data).write_bool(self.global_event)


@dataclass(frozen=True,slots=True)
class ItemStack:
    item_id:int
    count:int=1
    components:tuple=()  # canonical (component registry ID, encoded payload bytes)

    def write(self,w):
        w.write_varint(self.count).write_varint(self.item_id).write_varint(len(self.components)).write_varint(0)
        for kind,payload in self.components:w.write_varint(kind).write_bytes(payload)

    def same_item(self,other):return other is not None and self.item_id==other.item_id and self.components==other.components
    def with_count(self,count):return ItemStack(self.item_id,count,self.components)
    def _component(self,kind):return next((payload for key,payload in self.components if key==kind),None)
    def _with_component(self,kind,payload):
        entries=tuple((key,value) for key,value in self.components if key!=kind)
        if payload is not None:entries+=((kind,payload),)
        return ItemStack(self.item_id,self.count,tuple(sorted(entries)))
    @property
    def damage(self):
        payload=self._component(3)  # target 26.1 minecraft:damage is VarInt
        return PacketReader(payload).read_varint() if payload is not None else 0
    def with_damage(self,value):
        if type(value) is not int or not 0<=value<=0x7fffffff:raise ValueError('invalid item damage')
        return self._with_component(3,PacketWriter().write_varint(value).getvalue() if value else None)
    @property
    def custom_name(self):
        payload=self._component(CUSTOM_NAME_COMPONENT)
        return _decode_nbt_text(payload) if payload is not None else None
    def with_custom_name(self,name):
        if name is None or name=='':
            return self._with_component(CUSTOM_NAME_COMPONENT,None)
        if not isinstance(name,str) or len(name)>64:
            raise ValueError('custom_name must be a string up to 64 characters')
        from .. import nbt
        return self._with_component(CUSTOM_NAME_COMPONENT,nbt.encode_network_nbt(nbt.text_component(name)))
    @property
    def enchantments(self):
        from ...enchantments import ENCHANTMENTS_COMPONENT,read_enchantments
        payload=self._component(ENCHANTMENTS_COMPONENT)
        return read_enchantments(payload) if payload is not None else ()
    def with_enchantments(self,entries):
        from ...enchantments import ENCHANTMENTS_COMPONENT
        return self._with_enchantment_map(ENCHANTMENTS_COMPONENT,entries)
    @property
    def stored_enchantments(self):
        from ...enchantments import STORED_ENCHANTMENTS_COMPONENT,read_enchantments
        payload=self._component(STORED_ENCHANTMENTS_COMPONENT)
        return read_enchantments(payload) if payload is not None else ()
    def with_stored_enchantments(self,entries):
        from ...enchantments import STORED_ENCHANTMENTS_COMPONENT
        return self._with_enchantment_map(STORED_ENCHANTMENTS_COMPONENT,entries)
    def _with_enchantment_map(self,kind,entries):
        from ...enchantments import canonical_enchantments,enchantments_payload
        values=canonical_enchantments(entries)
        return self._with_component(kind,enchantments_payload(values) if values else None)
    def with_potion(self,potion):
        from ...potions import POTION_CONTENTS,potion_payload
        return self._with_component(POTION_CONTENTS,potion_payload(potion) if potion is not None else None)
    def is_potion(self,potion):
        from ...potions import POTION_CONTENTS,matches_potion
        payload=self._component(POTION_CONTENTS)
        return payload is not None and matches_potion(payload,potion)
    @property
    def stew_effects(self):
        payload=self._component(53)
        if payload is None:return ()
        r=PacketReader(payload);return tuple((r.read_varint(),r.read_varint()) for _ in range(limited_count(r,32)))
    def with_stew_effects(self,effects):
        if len(effects)>32:raise ValueError('stew effect limit exceeded')
        w=PacketWriter().write_varint(len(effects))
        for effect,duration in effects:
            if type(effect) is not int or not 0<=effect<40 or type(duration) is not int or not 0<=duration<=0x7fffffff:raise ValueError('invalid stew effect')
            w.write_varint(effect).write_varint(duration)
        return self._with_component(53,w.getvalue() if effects else None)
    @property
    def ominous_amplifier(self):
        payload=self._component(63)
        return PacketReader(payload).read_varint() if payload is not None else 0
    def with_ominous_amplifier(self,value):
        if type(value) is not int or not 0<=value<=4:raise ValueError('ominous amplifier must be 0..4')
        return self._with_component(63,PacketWriter().write_varint(value).getvalue() if value else None)
    @property
    def block_state(self):
        payload=self._component(76)  # target minecraft:block_state string properties
        if payload is None:return {}
        r=PacketReader(payload);return {r.read_string(64):r.read_string(128) for _ in range(limited_count(r,16))}
    def with_block_state(self,properties):
        if len(properties)>16:raise ValueError('item block-state property limit exceeded')
        w=PacketWriter().write_varint(len(properties))
        for key,value in sorted(properties.items()):
            if not isinstance(key,str) or not isinstance(value,str) or len(key)>64 or len(value)>128:raise ValueError('invalid item block-state property')
            w.write_string(key).write_string(value)
        return self._with_component(76,w.getvalue() if properties else None)
    @property
    def unbreakable(self):
        return self._component(4) is not None
    def with_unbreakable(self,value=True):
        return self._with_component(4,b'' if value else None)
    @property
    def dyed_color(self):
        payload=self._component(DYED_COLOR_COMPONENT)
        return struct.unpack('>i',payload)[0] if payload is not None and len(payload)==4 else None
    def with_dyed_color(self,rgb):
        if rgb is None:return self._with_component(DYED_COLOR_COMPONENT,None)
        if type(rgb) is not int or not -0x80000000<=rgb<=0xffffffff:raise ValueError('invalid dyed_color rgb')
        signed=rgb-0x100000000 if rgb>=0x80000000 else rgb
        return self._with_component(DYED_COLOR_COMPONENT,struct.pack('>i',signed))
    @property
    def map_id(self):
        payload=self._component(MAP_ID_COMPONENT)
        return PacketReader(payload).read_varint() if payload is not None else None
    def with_map_id(self,value):
        if value is None:return self._with_component(MAP_ID_COMPONENT,None)
        if type(value) is not int or not 0<=value<=0x7fffffff:raise ValueError('invalid map_id')
        return self._with_component(MAP_ID_COMPONENT,PacketWriter().write_varint(value).getvalue())
    @property
    def charged_projectiles(self):
        payload=self._component(CHARGED_PROJECTILES_COMPONENT)
        if payload is None:return ()
        return _read_template_list(PacketReader(payload),3)
    def with_charged_projectiles(self,items):
        if not items:return self._with_component(CHARGED_PROJECTILES_COMPONENT,None)
        if len(items)>3:raise ValueError('charged_projectiles limit exceeded')
        return self._with_component(CHARGED_PROJECTILES_COMPONENT,_write_template_list(items))
    @property
    def bundle_contents(self):
        payload=self._component(BUNDLE_CONTENTS_COMPONENT)
        if payload is None:return ()
        return _read_template_list(PacketReader(payload),64)
    def with_bundle_contents(self,items):
        if not items:return self._with_component(BUNDLE_CONTENTS_COMPONENT,None)
        if len(items)>64:raise ValueError('bundle_contents limit exceeded')
        return self._with_component(BUNDLE_CONTENTS_COMPONENT,_write_template_list(items))
    @property
    def container_items(self):
        payload=self._component(CONTAINER_COMPONENT)
        if payload is None:return ()
        return _read_opt_template_list(PacketReader(payload),54)
    def with_container_items(self,items):
        if not items or not any(item is not None for item in items):
            return self._with_component(CONTAINER_COMPONENT,None)
        if len(items)>54:raise ValueError('container component limit exceeded')
        last=max(i for i,it in enumerate(items) if it is not None)
        trimmed=items[:last+1]
        return self._with_component(CONTAINER_COMPONENT,_write_opt_template_list(trimmed))
    @property
    def writable_book_pages(self):
        payload=self._component(WRITABLE_BOOK_COMPONENT)
        if payload is None:return ()
        r=PacketReader(payload);n=limited_count(r,200)
        pages=[]
        for _ in range(n):
            text=r.read_string(1024)
            if r.read_bool():r.read_string(1024)
            pages.append(text)
        return tuple(pages)
    def with_writable_book_pages(self,pages):
        if not pages:return self._with_component(WRITABLE_BOOK_COMPONENT,None)
        if len(pages)>200:raise ValueError('writable book page limit exceeded')
        w=PacketWriter().write_varint(len(pages))
        for p in pages:
            if not isinstance(p,str) or len(p)>1024:raise ValueError('invalid writable book page')
            w.write_string(p).write_bool(False)
        return self._with_component(WRITABLE_BOOK_COMPONENT,w.getvalue())
    @property
    def written_book(self):
        payload=self._component(WRITTEN_BOOK_COMPONENT)
        if payload is None:return None
        r=PacketReader(payload)
        title=r.read_string(128)
        if r.read_bool():r.read_string(128)
        author=r.read_string(64)
        gen=r.read_varint()
        n=limited_count(r,200)
        pages=[]
        for _ in range(n):
            raw=_read_anon_nbt_bytes(r)
            if r.read_bool():_read_anon_nbt_bytes(r)
            txt=_decode_nbt_text(raw)
            pages.append('' if txt is None else txt)
        resolved=r.read_bool()
        return (title,author,tuple(pages),gen,resolved)
    def with_written_book(self,title,author,pages,*,generation=0,resolved=True):
        if title is None:return self._with_component(WRITTEN_BOOK_COMPONENT,None)
        if not isinstance(title,str) or len(title)>128 or not isinstance(author,str) or len(author)>64:
            raise ValueError('invalid written book header')
        if type(generation) is not int or not 0<=generation<=3 or len(pages)>200:
            raise ValueError('invalid written book generation/pages')
        from .. import nbt
        w=PacketWriter().write_string(title).write_bool(False).write_string(author).write_varint(generation).write_varint(len(pages))
        for p in pages:
            if not isinstance(p,str) or len(p)>1024:raise ValueError('invalid written book page')
            w.write_bytes(nbt.encode_network_nbt(nbt.text_component(p))).write_bool(False)
        w.write_bool(bool(resolved))
        return self._with_component(WRITTEN_BOOK_COMPONENT,w.getvalue())
    @property
    def instrument(self):
        payload=self._component(INSTRUMENT_COMPONENT)
        if payload is None:return None
        r=PacketReader(payload)
        if r.read_bool():return r.read_varint()-1
        return r.read_string(128)
    def with_instrument(self,value):
        if value is None:return self._with_component(INSTRUMENT_COMPONENT,None)
        w=PacketWriter()
        if isinstance(value,int):
            if not 0<=value<256:raise ValueError('invalid instrument ID')
            w.write_bool(True).write_varint(value+1)
        elif isinstance(value,str):
            w.write_bool(False).write_string(value)
        else:raise ValueError('invalid instrument value')
        return self._with_component(INSTRUMENT_COMPONENT,w.getvalue())
    @property
    def lodestone_tracker(self):
        payload=self._component(LODESTONE_TRACKER_COMPONENT)
        if payload is None:return None
        r=PacketReader(payload)
        target=(r.read_string(128),read_position(r)) if r.read_bool() else None
        return (target,r.read_bool())
    def with_lodestone_tracker(self,dimension,pos,*,tracked=True):
        if dimension is None or pos is None:
            if not tracked:return self._with_component(LODESTONE_TRACKER_COMPONENT,None)
            w=PacketWriter().write_bool(False).write_bool(bool(tracked))
            return self._with_component(LODESTONE_TRACKER_COMPONENT,w.getvalue())
        w=PacketWriter().write_bool(True).write_string(dimension)
        write_position(w,pos);w.write_bool(bool(tracked))
        return self._with_component(LODESTONE_TRACKER_COMPONENT,w.getvalue())
    @property
    def firework_explosion(self):
        payload=self._component(FIREWORK_EXPLOSION_COMPONENT)
        return _read_firework_explosion(PacketReader(payload)) if payload is not None else None
    def with_firework_explosion(self,explosion):
        if explosion is None:return self._with_component(FIREWORK_EXPLOSION_COMPONENT,None)
        return self._with_component(FIREWORK_EXPLOSION_COMPONENT,_write_firework_explosion(PacketWriter(),explosion).getvalue())
    @property
    def fireworks(self):
        payload=self._component(FIREWORKS_COMPONENT)
        if payload is None:return None
        r=PacketReader(payload);duration=r.read_varint()
        n=limited_count(r,256)
        return (duration,tuple(_read_firework_explosion(r) for _ in range(n)))
    def with_fireworks(self,flight_duration=1,explosions=()):
        if type(flight_duration) is not int or not 0<=flight_duration<=255 or len(explosions)>256:
            raise ValueError('invalid fireworks component')
        w=PacketWriter().write_varint(flight_duration).write_varint(len(explosions))
        for exp in explosions:_write_firework_explosion(w,exp)
        return self._with_component(FIREWORKS_COMPONENT,w.getvalue())
    @property
    def banner_patterns(self):
        payload=self._component(BANNER_PATTERNS_COMPONENT)
        if payload is None:return ()
        r=PacketReader(payload);n=limited_count(r,64)
        return tuple((r.read_varint()-1,r.read_varint()) for _ in range(n))
    def with_banner_patterns(self,layers):
        if not layers:return self._with_component(BANNER_PATTERNS_COMPONENT,None)
        if len(layers)>64:raise ValueError('banner pattern limit exceeded')
        w=PacketWriter().write_varint(len(layers))
        for pid,color in layers:
            if type(pid) is not int or pid<0 or type(color) is not int or not 0<=color<16:raise ValueError('invalid banner layer')
            w.write_varint(pid+1).write_varint(color)
        return self._with_component(BANNER_PATTERNS_COMPONENT,w.getvalue())
    @property
    def painting_variant(self):
        payload=self._component(PAINTING_VARIANT_COMPONENT)
        return PacketReader(payload).read_varint()-1 if payload is not None else None
    def with_painting_variant(self,variant_id):
        if variant_id is None:return self._with_component(PAINTING_VARIANT_COMPONENT,None)
        if type(variant_id) is not int or not 0<=variant_id<256:raise ValueError('invalid painting_variant')
        return self._with_component(PAINTING_VARIANT_COMPONENT,PacketWriter().write_varint(variant_id+1).getvalue())
    @property
    def axolotl_variant(self):
        payload=self._component(AXOLOTL_VARIANT_COMPONENT)
        return PacketReader(payload).read_varint() if payload is not None else None
    def with_axolotl_variant(self,variant_id):
        if variant_id is None:return self._with_component(AXOLOTL_VARIANT_COMPONENT,None)
        if type(variant_id) is not int or not 0<=variant_id<5:raise ValueError('invalid axolotl_variant')
        return self._with_component(AXOLOTL_VARIANT_COMPONENT,PacketWriter().write_varint(variant_id).getvalue())


def _read_anon_nbt_bytes(r):
    tag=r.read_ubyte();out=bytearray((tag,))
    if tag==0:return bytes(out)
    _skip_nbt_payload(tag,r,out,0);return bytes(out)

def _skip_nbt_payload(tag,r,out,depth):
    if depth>8:raise ProtocolError('nbt nesting exceeded')
    if tag==1:out.extend(r.read_bytes(1))
    elif tag==2:out.extend(r.read_bytes(2))
    elif tag in (3,5):out.extend(r.read_bytes(4))
    elif tag in (4,6):out.extend(r.read_bytes(8))
    elif tag==7:
        n=r.read_int();
        if not 0<=n<=4096:raise ProtocolError('nbt byte array limit')
        out.extend(struct.pack('>i',n));out.extend(r.read_bytes(n))
    elif tag==8:
        n=r.read_ushort()
        if n>4096:raise ProtocolError('nbt string limit')
        out.extend(struct.pack('>H',n));out.extend(r.read_bytes(n))
    elif tag==9:
        et=r.read_ubyte();n=r.read_int()
        if not 0<=n<=256:raise ProtocolError('nbt list limit')
        out.append(et);out.extend(struct.pack('>i',n))
        for _ in range(n):_skip_nbt_payload(et,r,out,depth+1)
    elif tag==10:
        while True:
            kind=r.read_ubyte();out.append(kind)
            if kind==0:break
            nlen=r.read_ushort()
            if nlen>256:raise ProtocolError('nbt key limit')
            out.extend(struct.pack('>H',nlen));out.extend(r.read_bytes(nlen))
            _skip_nbt_payload(kind,r,out,depth+1)
    elif tag==11:
        n=r.read_int()
        if not 0<=n<=1024:raise ProtocolError('nbt int array limit')
        out.extend(struct.pack('>i',n));out.extend(r.read_bytes(n*4))
    elif tag==12:
        n=r.read_int()
        if not 0<=n<=1024:raise ProtocolError('nbt long array limit')
        out.extend(struct.pack('>i',n));out.extend(r.read_bytes(n*8))
    else:raise ProtocolError('unsupported nbt tag')

def _read_firework_explosion(r):
    shape=r.read_varint()
    if not 0<=shape<=4:raise ProtocolError('invalid firework shape')
    colors=tuple(struct.unpack('>i',r.read_bytes(4))[0] for _ in range(limited_count(r,32)))
    fades=tuple(struct.unpack('>i',r.read_bytes(4))[0] for _ in range(limited_count(r,32)))
    return (shape,colors,fades,r.read_bool(),r.read_bool())

def _write_firework_explosion(w,exp):
    shape,colors,fades,trail,twinkle=exp
    if type(shape) is not int or not 0<=shape<=4 or len(colors)>32 or len(fades)>32:
        raise ValueError('invalid firework explosion')
    w.write_varint(shape).write_varint(len(colors))
    for c in colors:w.write_bytes(struct.pack('>i',int(c)))
    w.write_varint(len(fades))
    for c in fades:w.write_bytes(struct.pack('>i',int(c)))
    w.write_bool(bool(trail)).write_bool(bool(twinkle))
    return w

def write_item_template(w,item):
    """26.1 ItemStackTemplate: itemId first, then itemCount."""
    w.write_varint(item.item_id).write_varint(item.count).write_varint(len(item.components)).write_varint(0)
    for kind,payload in item.components:w.write_varint(kind).write_bytes(payload)

def _write_template_list(items):
    w=PacketWriter().write_varint(len(items))
    for item in items:write_item_template(w,item)
    return w.getvalue()

def _write_opt_template_list(items):
    w=PacketWriter().write_varint(len(items))
    for item in items:
        w.write_bool(item is not None)
        if item is not None:write_item_template(w,item)
    return w.getvalue()

def _read_component_into_stack(stack,kind,source,depth):
    if kind==3:return stack.with_damage(limited_count(source,0x7fffffff))
    if kind==4:return stack.with_unbreakable(True)
    if kind==CUSTOM_NAME_COMPONENT:
        raw=_read_anon_nbt_bytes(source)
        if not 1<=len(raw)<=1024 or raw[0] not in (8,10):raise ProtocolError('invalid custom_name component')
        return stack._with_component(CUSTOM_NAME_COMPONENT,raw)
    if kind in (13,42):
        from ...enchantments import read_enchantments,enchantments_payload
        entries=read_enchantments(source.read_rest()) if depth==0 else None
        if entries is None:
            n=limited_count(source,43);entries=tuple((source.read_varint(),source.read_varint()) for _ in range(n))
        return stack._with_enchantment_map(kind,entries)
    if kind==DYED_COLOR_COMPONENT:
        return stack.with_dyed_color(struct.unpack('>i',source.read_bytes(4))[0])
    if kind==MAP_ID_COMPONENT:
        return stack.with_map_id(limited_count(source,0x7fffffff))
    if kind in (CHARGED_PROJECTILES_COMPONENT,BUNDLE_CONTENTS_COMPONENT):
        if depth>=2:raise ProtocolError('nested item container depth exceeded')
        items=_read_template_list(source,64 if kind==BUNDLE_CONTENTS_COMPONENT else 3,depth+1)
        return stack.with_charged_projectiles(items) if kind==CHARGED_PROJECTILES_COMPONENT else stack.with_bundle_contents(items)
    if kind==51:
        from ...potions import canonical_potion_payload
        if depth==0:return stack._with_component(kind,canonical_potion_payload(source.read_rest()))
        start=source.pos
        has_b=source.read_bool()
        if has_b:source.read_varint()
        if source.read_bool():source.read_bytes(4)
        for _ in range(limited_count(source,32)):
            source.read_varint();source.read_varint();source.read_varint()
            source.read_bool();source.read_bool();source.read_bool();source.read_bool()
        if source.read_bool():source.read_string(128)
        return stack._with_component(kind,source.data[start:source.pos])
    if kind==53:
        try:return stack.with_stew_effects(tuple((source.read_varint(),source.read_varint()) for _ in range(limited_count(source,32))))
        except ValueError:raise ProtocolError('invalid stew effect') from None
    if kind==WRITABLE_BOOK_COMPONENT:
        pages=[]
        for _ in range(limited_count(source,200)):
            txt=source.read_string(1024)
            if source.read_bool():source.read_string(1024)
            pages.append(txt)
        return stack.with_writable_book_pages(tuple(pages))
    if kind==WRITTEN_BOOK_COMPONENT:
        title=source.read_string(128)
        if source.read_bool():source.read_string(128)
        author=source.read_string(64)
        gen=limited_count(source,3)
        pages=[]
        for _ in range(limited_count(source,200)):
            raw=_read_anon_nbt_bytes(source)
            if source.read_bool():_read_anon_nbt_bytes(source)
            t=_decode_nbt_text(raw);pages.append('' if t is None else t)
        resolved=source.read_bool()
        return stack.with_written_book(title,author,tuple(pages),generation=gen,resolved=resolved)
    if kind==INSTRUMENT_COMPONENT:
        val=(source.read_varint()-1) if source.read_bool() else source.read_string(128)
        try:return stack.with_instrument(val)
        except ValueError:raise ProtocolError('invalid instrument') from None
    if kind==63:
        try:return stack.with_ominous_amplifier(source.read_varint())
        except ValueError:raise ProtocolError('invalid ominous amplifier') from None
    if kind==LODESTONE_TRACKER_COMPONENT:
        target=(source.read_string(128),read_position(source)) if source.read_bool() else None
        tracked=source.read_bool()
        return stack.with_lodestone_tracker(*(target if target is not None else (None,None)),tracked=tracked)
    if kind==FIREWORK_EXPLOSION_COMPONENT:
        return stack.with_firework_explosion(_read_firework_explosion(source))
    if kind==FIREWORKS_COMPONENT:
        dur=limited_count(source,255);exps=tuple(_read_firework_explosion(source) for _ in range(limited_count(source,256)))
        return stack.with_fireworks(dur,exps)
    if kind==BANNER_PATTERNS_COMPONENT:
        layers=tuple((source.read_varint()-1,limited_count(source,15)) for _ in range(limited_count(source,64)))
        try:return stack.with_banner_patterns(layers)
        except ValueError:raise ProtocolError('invalid banner_patterns') from None
    if kind==BASE_COLOR_COMPONENT:
        color=limited_count(source,15)
        return stack._with_component(BASE_COLOR_COMPONENT,PacketWriter().write_varint(color).getvalue())
    if kind==POT_DECORATIONS_COMPONENT:
        decs=tuple(source.read_varint() for _ in range(limited_count(source,4)))
        w=PacketWriter().write_varint(len(decs))
        for d in decs:w.write_varint(d)
        return stack._with_component(POT_DECORATIONS_COMPONENT,w.getvalue())
    if kind==CONTAINER_COMPONENT:
        if depth>=2:raise ProtocolError('nested container component depth exceeded')
        return stack.with_container_items(_read_opt_template_list(source,54,depth+1))
    if kind==76:
        properties={}
        for _ in range(limited_count(source,16)):
            name=source.read_string(64);value=source.read_string(128)
            if name in properties:raise ProtocolError('duplicate item block-state property')
            properties[name]=value
        return stack.with_block_state(properties)
    if kind==PAINTING_VARIANT_COMPONENT:
        val=source.read_varint()-1
        try:return stack.with_painting_variant(val)
        except ValueError:raise ProtocolError('invalid painting_variant') from None
    if kind==AXOLOTL_VARIANT_COMPONENT:
        val=source.read_varint()
        try:return stack.with_axolotl_variant(val)
        except ValueError:raise ProtocolError('invalid axolotl_variant') from None
    raise ProtocolError('unsupported nested component')

def read_item_template(r,depth=0):
    if depth>2:raise ProtocolError('item template nesting exceeded')
    item=r.read_varint();count=limited_count(r,99)
    added,removed=limited_count(r,110),limited_count(r,110)
    stack=ItemStack(item,count);seen=set()
    for _ in range(added):
        kind=limited_count(r,109)
        if kind in seen:raise ProtocolError('duplicate template component')
        seen.add(kind)
        if kind in _VALID_COMPONENT_IDS:
            stack=_read_component_into_stack(stack,kind,r,depth)
        else:raise ProtocolError('unsupported template component')
    for _ in range(removed):limited_count(r,109)
    return stack

def _read_template_list(r,maximum,depth=0):
    return tuple(read_item_template(r,depth) for _ in range(limited_count(r,maximum)))

def _read_opt_template_list(r,maximum,depth=0):
    return tuple(read_item_template(r,depth) if r.read_bool() else None for _ in range(limited_count(r,maximum)))

def write_slot(w,item):
    if item is None: w.write_varint(0)
    else: item.write(w)


def limited_count(r,maximum):
    n=r.read_varint()
    if not 0<=n<=maximum: raise ProtocolError('gameplay array exceeds limit')
    return n


def read_untrusted_slot(r):
    count=limited_count(r,99)
    if count==0: return None
    item=r.read_varint()
    added,removed=limited_count(r,110),limited_count(r,110)
    stack=ItemStack(item,count);seen=set()
    for _ in range(added):
        kind=limited_count(r,109)
        size=limited_count(r,32768)
        payload=r.read_bytes(size)
        if kind in seen:raise ProtocolError('duplicate item component')
        seen.add(kind)
        if kind in _VALID_COMPONENT_IDS:
            source=PacketReader(payload)
            stack=_read_component_into_stack(stack,kind,source,0)
            if source.remaining():raise ProtocolError('item component trailing bytes')
    for _ in range(removed): limited_count(r,109)
    return stack


def skip_hashed_slot(r):
    if not r.read_bool(): return
    r.read_varint(); limited_count(r,99)
    for _ in range(limited_count(r,110)):
        limited_count(r,109); r.read_int()
    for _ in range(limited_count(r,110)): limited_count(r,109)


@register(State.PLAY,Direction.SERVERBOUND,'block_dig')
@dataclass(slots=True)
class PlayerDigging(Packet):
    status:int
    location:tuple
    face:int
    sequence:int
    @classmethod
    def read(cls,r): return cls(r.read_varint(),read_position(r),r.read_byte(),r.read_varint())


@register(State.PLAY,Direction.SERVERBOUND,'block_place')
@dataclass(slots=True)
class UseItemOn(Packet):
    hand:int
    location:tuple
    face:int
    cursor:tuple
    inside:bool
    border_hit:bool
    sequence:int
    @classmethod
    def read(cls,r):
        return cls(r.read_varint(),read_position(r),r.read_varint(),
                   (r.read_float(),r.read_float(),r.read_float()),r.read_bool(),r.read_bool(),r.read_varint())


@register(State.PLAY,Direction.SERVERBOUND,'set_creative_slot')
@dataclass(slots=True)
class SetCreativeSlot(Packet):
    slot:int
    item:ItemStack|None
    @classmethod
    def read(cls,r): return cls(r.read_short(),read_untrusted_slot(r))


@register(State.PLAY,Direction.SERVERBOUND,'held_item_slot')
@dataclass(slots=True)
class SelectHotbar(Packet):
    slot:int
    @classmethod
    def read(cls,r): return cls(r.read_short())


@register(State.PLAY,Direction.SERVERBOUND,'pick_item_from_block')
@dataclass(slots=True)
class PickBlock(Packet):
    location:tuple
    include_data:bool
    @classmethod
    def read(cls,r): return cls(read_position(r),r.read_bool())


@register(State.PLAY,Direction.SERVERBOUND,'pick_item_from_entity')
@dataclass(slots=True)
class PickEntity(Packet):
    entity_id:int
    include_data:bool
    @classmethod
    def read(cls,r):return cls(r.read_varint(),r.read_bool())


@register(State.PLAY,Direction.SERVERBOUND,'use_entity')
@dataclass(slots=True)
class EntityInteract(Packet):
    entity_id:int
    hand:int
    location:tuple
    sneaking:bool
    @classmethod
    def read(cls,r):
        from ..vectors import read_lp_vec3
        return cls(r.read_varint(),r.read_varint(),read_lp_vec3(r),r.read_bool())


@register(State.PLAY,Direction.SERVERBOUND,'abilities')
@dataclass(slots=True)
class ClientAbilities(Packet):
    flags:int
    @classmethod
    def read(cls,r): return cls(r.read_byte())


@register(State.PLAY,Direction.SERVERBOUND,'arm_animation')
@dataclass(slots=True)
class SwingArm(Packet):
    hand:int
    @classmethod
    def read(cls,r): return cls(r.read_varint())


@register(State.PLAY,Direction.SERVERBOUND,'player_input')
@dataclass(slots=True)
class PlayerInput(Packet):
    inputs:int
    @classmethod
    def read(cls,r): return cls(r.read_ubyte())


@register(State.PLAY,Direction.SERVERBOUND,'entity_action')
@dataclass(slots=True)
class PlayerAction(Packet):
    STOP_SLEEPING=0
    START_SPRINTING=1
    STOP_SPRINTING=2
    START_RIDING_JUMP=3
    STOP_RIDING_JUMP=4
    OPEN_INVENTORY=5
    START_FALL_FLYING=6
    entity_id:int
    action:int
    jump_boost:int
    @classmethod
    def read(cls,r): return cls(r.read_varint(),r.read_varint(),r.read_varint())


@register(State.PLAY,Direction.SERVERBOUND,'use_item')
@dataclass(slots=True)
class UseItem(Packet):
    hand:int
    sequence:int
    yaw:float
    pitch:float
    @classmethod
    def read(cls,r): return cls(r.read_varint(),r.read_varint(),r.read_float(),r.read_float())


@register(State.PLAY,Direction.SERVERBOUND,'window_click')
@dataclass(slots=True)
class ContainerClick(Packet):
    window:int
    state:int
    slot:int
    button:int
    mode:int
    @classmethod
    def read(cls,r):
        result=cls(r.read_varint(),r.read_varint(),r.read_short(),r.read_byte(),r.read_varint())
        for _ in range(limited_count(r,128)):
            r.read_short(); skip_hashed_slot(r)
        skip_hashed_slot(r)
        return result


@register(State.PLAY,Direction.SERVERBOUND,'close_window')
@dataclass(slots=True)
class CloseContainer(Packet):
    window:int
    @classmethod
    def read(cls,r): return cls(r.read_varint())


@register(State.PLAY,Direction.SERVERBOUND,'name_item')
@dataclass(slots=True)
class NameItem(Packet):
    name:str
    @classmethod
    def read(cls,r): return cls(r.read_string(32767))


@register(State.PLAY,Direction.SERVERBOUND,'enchant_item')
@dataclass(slots=True)
class ContainerButtonClick(Packet):
    window:int
    button:int
    @classmethod
    def read(cls,r): return cls(r.read_varint(),r.read_varint())


@register(State.PLAY,Direction.CLIENTBOUND,'block_change')
@dataclass(slots=True)
class BlockUpdate(Packet):
    location:tuple
    state:int
    def write(self,w): write_position(w,self.location); w.write_varint(self.state)


@register(State.PLAY,Direction.CLIENTBOUND,'acknowledge_player_digging')
@dataclass(slots=True)
class BlockAck(Packet):
    sequence:int
    def write(self,w): w.write_varint(self.sequence)


@register(State.PLAY,Direction.CLIENTBOUND,'held_item_slot')
@dataclass(slots=True)
class SetHotbar(Packet):
    slot:int
    def write(self,w): w.write_varint(self.slot)


@register(State.PLAY,Direction.CLIENTBOUND,'window_items')
@dataclass(slots=True)
class ContainerContent(Packet):
    state:int
    slots:object
    cursor:ItemStack|None=None
    window:int=0
    def write(self,w):
        w.write_varint(self.window).write_varint(self.state).write_varint(len(self.slots))
        for item in self.slots: write_slot(w,item)
        write_slot(w,self.cursor)


@register(State.PLAY,Direction.CLIENTBOUND,'set_slot')
@dataclass(slots=True)
class ContainerSlot(Packet):
    state:int
    slot:int
    item:ItemStack|None
    window:int=0
    def write(self,w):
        w.write_varint(self.window).write_varint(self.state).write_short(self.slot)
        write_slot(w,self.item)


@register(State.PLAY,Direction.CLIENTBOUND,'set_player_inventory')
@dataclass(slots=True)
class SetPlayerInventorySlot(Packet):
    """Native inventory slots 0..40, independent of the currently open menu."""
    slot:int
    item:ItemStack|None
    def write(self,w):
        w.write_varint(self.slot);write_slot(w,self.item)


@register(State.PLAY,Direction.CLIENTBOUND,'multi_block_change')
@dataclass(slots=True)
class SectionBlocksUpdate(Packet):
    chunk_x:int
    section_y:int
    chunk_z:int
    records:tuple

    def write(self,w):
        if not (-2097152<=self.chunk_x<2097152 and -2097152<=self.chunk_z<2097152 and -524288<=self.section_y<524288):
            raise ValueError('section outside protocol bounds')
        position=((self.chunk_x&0x3fffff)<<42)|((self.chunk_z&0x3fffff)<<20)|(self.section_y&0xfffff)
        w.write_ulong(position).write_varint(len(self.records))
        for x,y,z,state in self.records:
            if not (0<=x<16 and 0<=y<16 and 0<=z<16 and 0<=state<=29872):
                raise ValueError('invalid section update record')
            w.write_varlong((state<<12)|(x<<8)|(z<<4)|y)


@register(State.PLAY,Direction.CLIENTBOUND,'open_window')
@dataclass(slots=True)
class OpenScreen(Packet):
    window:int
    menu_type:int
    title:object
    def write(self,w):
        from .. import nbt
        w.write_varint(self.window).write_varint(self.menu_type)
        w.write_bytes(nbt.encode_network_nbt(self.title))


@register(State.PLAY,Direction.CLIENTBOUND,'close_window')
@dataclass(slots=True)
class CloseScreen(Packet):
    window:int
    def write(self,w):w.write_varint(self.window)


@register(State.PLAY,Direction.CLIENTBOUND,'block_break_animation')
@dataclass(slots=True)
class BlockBreakAnimation(Packet):
    entity_id:int
    position:tuple
    stage:int
    def write(self,w):
        if not -1<=self.stage<=9:raise ValueError('invalid block break stage')
        w.write_varint(self.entity_id);write_position(w,self.position);w.write_byte(self.stage)
