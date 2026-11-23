"""Shared pinned metadata and canonical applied/stored enchantment maps."""
from functools import lru_cache
import json
from pathlib import Path

ENCHANTMENTS_COMPONENT = 13  # Native 26.1 BuiltInRegistries.DATA_COMPONENT_TYPE.
STORED_ENCHANTMENTS_COMPONENT = 42


@lru_cache(maxsize=1)
def landing_data():
    data=json.loads((Path(__file__).parent/'data/landing.json').read_text(encoding='utf-8'))
    if data['enchantments_component_id']!=ENCHANTMENTS_COMPONENT:raise ValueError('Enchantment component contract changed')
    return data


def canonical_enchantments(entries):
    names=landing_data()['enchantment_registry'];out={};seen=set()
    source=entries.items() if hasattr(entries,'items') else entries
    for key,level in source:
        if len(seen)>=len(names):raise ValueError('enchantment count exceeds registry')
        if isinstance(key,str):
            name=key if ':' in key else 'minecraft:'+key
            try:key=names.index(name)
            except ValueError:raise ValueError('unknown enchantment: '+name) from None
        if type(key) is not int or not 0<=key<len(names) or key in seen:raise ValueError('invalid or duplicate enchantment')
        if type(level) is not int or not 0<=level<=255:raise ValueError('enchantment level must be 0..255')
        seen.add(key)
        if level:out[key]=level
    return tuple(sorted(out.items()))


def read_enchantments(payload):
    from .protocol.buffer import PacketReader,ProtocolError
    r=PacketReader(payload);count=r.read_varint()
    if not 0<=count<=len(landing_data()['enchantment_registry']):raise ProtocolError('enchantment count exceeds registry')
    try:result=canonical_enchantments(tuple((r.read_varint(),r.read_varint()) for _ in range(count)))
    except ValueError:raise ProtocolError('invalid enchantment component') from None
    if r.remaining():raise ProtocolError('enchantment component trailing bytes')
    return result


def enchantments_payload(entries):
    from .protocol.buffer import PacketWriter
    w=PacketWriter().write_varint(len(entries))
    for identity,level in entries:w.write_varint(identity).write_varint(level)
    return w.getvalue()
