"""Validated Minecraft 26.1 potion contents, stored as canonical bytes."""
from functools import lru_cache
import json
from pathlib import Path

from .protocol.buffer import PacketReader, PacketWriter, ProtocolError


POTION_CONTENTS = 51


@lru_cache(maxsize=1)
def potion_registry():
    data = json.loads((Path(__file__).parent / 'data/potions.json').read_bytes())
    if (data['minecraft'], data['protocol'], data['component']) != ('26.1', 775, POTION_CONTENTS):
        raise ValueError('potion contents data does not match the protocol')
    return tuple(data['names']), data['effects']


def potion_id(potion):
    names, _ = potion_registry()
    if isinstance(potion, str):
        name = potion if ':' in potion else 'minecraft:' + potion
        try:
            return names.index(name)
        except ValueError:
            raise ValueError('unknown potion: ' + name) from None
    if type(potion) is not int or not 0 <= potion < len(names):
        raise ValueError('invalid potion ID')
    return potion


def potion_payload(potion):
    return PacketWriter().write_bool(True).write_varint(potion_id(potion)).write_bytes(b'\0\0\0').getvalue()


def _header(reader):
    names, _ = potion_registry()
    base = reader.read_varint() if reader.read_bool() else None
    if base is not None and not 0 <= base < len(names):
        raise ProtocolError('invalid base potion ID')
    color = reader.read_int() if reader.read_bool() else None
    count = reader.read_varint()
    if not 0 <= count <= reader.remaining() // 7:
        raise ProtocolError('invalid potion effect count')
    return base, color, count


def plain_potion_id(payload):
    """Get the native base potion ID when there are no custom effects."""
    base, _, count = _header(PacketReader(payload))
    return base if count == 0 else None


def matches_potion(payload, potion):
    """Match the native PotionContents.is rule used by cauldrons."""
    base = plain_potion_id(payload)
    return base is not None and base == potion_id(potion)


def _details(reader):
    amplifier, duration = reader.read_varint(), reader.read_varint()
    if not (-2**31 <= amplifier < 2**31 and -2**31 <= duration < 2**31):
        raise ProtocolError('invalid potion effect details')
    return max(0, min(255, amplifier)), duration, *(reader.read_bool() for _ in range(4))


def canonical_potion_payload(payload):
    if len(payload) > 16384:
        raise ProtocolError('potion contents exceeds item component limit')
    reader, writer = PacketReader(payload), PacketWriter()
    base, color, count = _header(reader)
    writer.write_bool(base is not None)
    if base is not None:
        writer.write_varint(base)
    writer.write_bool(color is not None)
    if color is not None:
        writer.write_int(color)
    writer.write_varint(count)
    _, effect_count = potion_registry()
    for _ in range(count):
        effect = reader.read_varint()
        if not 0 <= effect < effect_count:
            raise ProtocolError('invalid potion effect ID')
        amplifier, duration, ambient, particles, icon, hidden = _details(reader)
        writer.write_varint(effect).write_varint(amplifier).write_varint(duration)
        writer.write_bool(ambient).write_bool(particles).write_bool(icon).write_bool(False)
        # The native potion stream re-encodes effect copies without hidden
        # effects. Read incoming chains iteratively within the payload budget.
        while hidden:
            hidden = _details(reader)[-1]
    named = reader.read_bool()
    writer.write_bool(named)
    if named:
        writer.write_string(reader.read_string())
    if reader.remaining():
        raise ProtocolError('potion contents trailing bytes')
    return writer.getvalue()
