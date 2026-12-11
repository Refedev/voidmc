"""Lazy shared compact gameplay metadata, never loaded by a bare Server."""
from array import array
from functools import lru_cache
from pathlib import Path
import json
import sys
import struct


class GameData:
    __slots__=('flags','state_items','item_states','item_stacks','materials','items','item_metadata','_names')

    def __init__(self):
        root=Path(__file__).parent/'data'
        metadata=json.loads((root/'gameplay.json').read_text(encoding='utf-8'))
        self.materials=metadata['materials']
        self.items=metadata['items']
        self.flags=(root/'block_flags.bin').read_bytes()
        self.item_states=array('H'); self.item_states.frombytes((root/'item_states.bin').read_bytes())
        if sys.byteorder!='little': self.item_states.byteswap()
        self.state_items=array('H'); self.state_items.frombytes((root/'state_items.bin').read_bytes())
        if sys.byteorder!='little': self.state_items.byteswap()
        self.item_stacks=(root/'item_stacks.bin').read_bytes()
        self.item_metadata=(root/'item_metadata.bin').read_bytes()
        self._names=None

    def _item_names(self):
        if self._names is None:self._names=(Path(__file__).parent/'data/item_names.bin').read_bytes()
        return self._names

    def item_id(self,name):
        if not isinstance(name,str):raise ValueError('invalid item name')
        name=name.removeprefix('minecraft:').encode('utf-8');names=self._item_names()
        count=struct.unpack_from('<H',names)[0];base=2+count*8;lo,hi=0,count
        while lo<hi:
            mid=(lo+hi)//2;at=base+struct.unpack_from('<I',names,2+mid*4)[0]
            value=names[at+2:names.index(0,at+2)]
            if value<name:lo=mid+1
            elif value>name:hi=mid
            else:return struct.unpack_from('<H',names,at)[0]
        raise ValueError('unknown item name: '+name.decode('utf-8'))

    def item_name(self,item_id):
        if type(item_id) is not int or not 0<=item_id<len(self.item_stacks):raise ValueError('invalid item ID')
        names=self._item_names();count=struct.unpack_from('<H',names)[0];base=2+count*8
        at=base+struct.unpack_from('<I',names,2+count*4+item_id*4)[0]
        return 'minecraft:'+names[at+2:names.index(0,at+2)].decode('utf-8')

    def item_info(self,item_id):return struct.unpack_from('<HBBHB',self.item_metadata,item_id*7)

    def valid_item(self,item,*,_depth=0):
        if item is None:return True
        from .protocol.packets.gameplay import (
            ItemStack, limited_count, read_item_template, _read_anon_nbt_bytes,
            _read_firework_explosion, read_position, _VALID_COMPONENT_IDS,
            DYED_COLOR_COMPONENT, MAP_ID_COMPONENT, CHARGED_PROJECTILES_COMPONENT,
            BUNDLE_CONTENTS_COMPONENT, WRITABLE_BOOK_COMPONENT, WRITTEN_BOOK_COMPONENT,
            INSTRUMENT_COMPONENT, LODESTONE_TRACKER_COMPONENT, FIREWORK_EXPLOSION_COMPONENT,
            FIREWORKS_COMPONENT, BANNER_PATTERNS_COMPONENT, BASE_COLOR_COMPONENT,
            POT_DECORATIONS_COMPONENT, CONTAINER_COMPONENT,
            PAINTING_VARIANT_COMPONENT, AXOLOTL_VARIANT_COMPONENT,
        )
        from .protocol.buffer import PacketReader,ProtocolError
        if (not isinstance(item,ItemStack) or type(item.item_id) is not int or not 0<item.item_id<len(self.item_stacks) or
            type(item.count) is not int or not 0<item.count<=self.item_stacks[item.item_id] or type(item.components) is not tuple or len(item.components)>8):return False
        if not item.components:return True
        seen=set();size=0
        try:
            for kind,payload in item.components:
                if type(kind) is not int or kind not in _VALID_COMPONENT_IDS or kind in seen or not isinstance(payload,bytes):return False
                seen.add(kind);size+=len(payload)
                if size>32768:return False
                r=PacketReader(payload)
                if kind==3:
                    damage=r.read_varint();maximum=self.item_info(item.item_id)[0]
                    if damage<0 or damage>=maximum:return False
                elif kind==4:
                    pass
                elif kind==6:
                    if not payload or len(payload)>1024 or payload[0] not in (8,10):return False
                    r.read_rest()
                elif kind in (13,42):
                    from .enchantments import read_enchantments,enchantments_payload
                    values=read_enchantments(payload)
                    if not values or payload!=enchantments_payload(values):return False
                    r.read_rest()
                elif kind==DYED_COLOR_COMPONENT:
                    if len(payload)!=4:return False
                    r.read_bytes(4)
                elif kind==MAP_ID_COMPONENT:
                    if not 0<=r.read_varint()<=0x7fffffff:return False
                elif kind in (CHARGED_PROJECTILES_COMPONENT,BUNDLE_CONTENTS_COMPONENT):
                    if _depth>=2:return False
                    cap=3 if kind==CHARGED_PROJECTILES_COMPONENT else 64
                    for _ in range(limited_count(r,cap)):
                        sub=read_item_template(r,_depth+1)
                        if not self.valid_item(sub,_depth=_depth+1):return False
                elif kind==51:
                    from .potions import canonical_potion_payload
                    if canonical_potion_payload(payload)!=payload:return False
                    r.read_rest()
                elif kind==53:
                    count=r.read_varint()
                    if not 0<=count<=32:return False
                    for _ in range(count):
                        if not 0<=r.read_varint()<40 or not 0<=r.read_varint()<=0x7fffffff:return False
                elif kind==WRITABLE_BOOK_COMPONENT:
                    for _ in range(limited_count(r,200)):
                        r.read_string(1024)
                        if r.read_bool():r.read_string(1024)
                elif kind==WRITTEN_BOOK_COMPONENT:
                    r.read_string(128)
                    if r.read_bool():r.read_string(128)
                    r.read_string(64);limited_count(r,3)
                    for _ in range(limited_count(r,200)):
                        _read_anon_nbt_bytes(r)
                        if r.read_bool():_read_anon_nbt_bytes(r)
                    r.read_bool()
                elif kind==INSTRUMENT_COMPONENT:
                    if r.read_bool():
                        if not 1<=r.read_varint()<=256:return False
                    else:r.read_string(128)
                elif kind==63:
                    if item.item_id!=self.item_id('ominous_bottle') or not 0<=r.read_varint()<=4:return False
                elif kind==LODESTONE_TRACKER_COMPONENT:
                    if r.read_bool():r.read_string(128);read_position(r)
                    r.read_bool()
                elif kind==FIREWORK_EXPLOSION_COMPONENT:
                    _read_firework_explosion(r)
                elif kind==FIREWORKS_COMPONENT:
                    limited_count(r,255)
                    for _ in range(limited_count(r,256)):_read_firework_explosion(r)
                elif kind==BANNER_PATTERNS_COMPONENT:
                    for _ in range(limited_count(r,64)):
                        if not 1<=r.read_varint()<=256 or not 0<=r.read_varint()<16:return False
                elif kind==BASE_COLOR_COMPONENT:
                    limited_count(r,15)
                elif kind==POT_DECORATIONS_COMPONENT:
                    for _ in range(limited_count(r,4)):r.read_varint()
                elif kind==CONTAINER_COMPONENT:
                    if _depth>=2:return False
                    for _ in range(limited_count(r,54)):
                        if r.read_bool():
                            sub=read_item_template(r,_depth+1)
                            if self.item_name(sub.item_id).endswith('shulker_box') or not self.valid_item(sub,_depth=_depth+1):
                                return False
                elif kind==PAINTING_VARIANT_COMPONENT:
                    if not 1<=r.read_varint()<=256:return False
                elif kind==AXOLOTL_VARIANT_COMPONENT:
                    limited_count(r,4)
                else:
                    if self.block_for_item(item.item_id) is None:return False
                    count=r.read_varint()
                    if not 0<=count<=16:return False
                    keys=set()
                    for _ in range(count):
                        key=r.read_string(64);r.read_string(128)
                        if key in keys:return False
                        keys.add(key)
                if r.remaining():return False
        except (ProtocolError,TypeError,ValueError):return False
        return True

    def fluid(self,state):
        return bool(self.flags[state]&1)

    def replaceable(self,state):
        return bool(self.flags[state]&2)

    def solid(self,state):
        return bool(self.flags[state]&4)

    def item_for_state(self,state):
        item=self.state_items[state]
        return None if item==65535 else item

    def block_for_item(self,item):
        state=self.item_states[item]
        return None if state==65535 else state


@lru_cache(maxsize=1)
def game_data():
    return GameData()
