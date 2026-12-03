"""26.1 gameplay packet subset. Fields verified against minecraft-data 26.1."""
from dataclasses import dataclass
import math
import struct
from ..buffer import ProtocolError,PacketReader,PacketWriter
from ..packet import Packet, register
from ..state import State, Direction

CUSTOM_NAME_COMPONENT = 6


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
    # UntrustedSlot components are length-prefixed in 26.1. Preserve only the
    # validated damage/enchantment/potion/stew/ominous/block-state subset.
    stack=ItemStack(item,count);seen=set()
    for _ in range(added):
        kind=limited_count(r,109)
        size=limited_count(r,16384)
        payload=r.read_bytes(size)
        if kind in seen:raise ProtocolError('duplicate item component')
        seen.add(kind)
        if kind==3:
            source=PacketReader(payload);value=limited_count(source,0x7fffffff)
            if source.remaining():raise ProtocolError('damage component trailing bytes')
            stack=stack.with_damage(value)
        elif kind==CUSTOM_NAME_COMPONENT:
            if not 1<=len(payload)<=1024 or payload[0] not in (8,10):raise ProtocolError('invalid custom_name component')
            stack=stack._with_component(CUSTOM_NAME_COMPONENT,payload)
        elif kind in (13,42):
            from ...enchantments import read_enchantments
            stack=stack._with_enchantment_map(kind,read_enchantments(payload))
        elif kind==51:
            from ...potions import canonical_potion_payload
            stack=stack._with_component(kind,canonical_potion_payload(payload))
        elif kind==53:
            source=PacketReader(payload)
            try:stack=stack.with_stew_effects(tuple((source.read_varint(),source.read_varint()) for _ in range(limited_count(source,32))))
            except ValueError:raise ProtocolError('invalid stew effect') from None
            if source.remaining():raise ProtocolError('stew component trailing bytes')
        elif kind==63:
            source=PacketReader(payload)
            try:stack=stack.with_ominous_amplifier(source.read_varint())
            except ValueError:raise ProtocolError('invalid ominous amplifier') from None
            if source.remaining():raise ProtocolError('ominous component trailing bytes')
        elif kind==76:
            source=PacketReader(payload);properties={}
            for _ in range(limited_count(source,16)):
                name=source.read_string(64);value=source.read_string(128)
                if name in properties:raise ProtocolError('duplicate item block-state property')
                properties[name]=value
            if source.remaining():raise ProtocolError('block-state component trailing bytes')
            stack=stack.with_block_state(properties)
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
