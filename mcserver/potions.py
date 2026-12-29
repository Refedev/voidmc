"""Validated Minecraft 26.1 potion contents, stored as canonical bytes."""
from functools import lru_cache
import json
from pathlib import Path

from .protocol.buffer import PacketReader, PacketWriter, ProtocolError


POTION_CONTENTS = 51

# 26.1 entity_type/inverted_healing_and_harm expands the undead tag.
INVERTED_HEALING = frozenset((
    "husk", "camel_husk", "zombie_nautilus", "zombie_horse", "skeleton_horse", "parched",
    "zombie", "skeleton", "drowned", "stray", "bogged", "wither_skeleton",
    "zombified_piglin", "phantom", "wither", "zoglin", "zombie_villager",
))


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


_BASE_POTION_EFFECTS: dict[str, tuple[tuple[int, int, int, int], ...]] = {
    'minecraft:night_vision': ((15, 0, 3600, 6),),
    'minecraft:long_night_vision': ((15, 0, 9600, 6),),
    'minecraft:invisibility': ((13, 0, 3600, 6),),
    'minecraft:long_invisibility': ((13, 0, 9600, 6),),
    'minecraft:leaping': ((7, 0, 3600, 6),),
    'minecraft:long_leaping': ((7, 0, 9600, 6),),
    'minecraft:strong_leaping': ((7, 1, 1800, 6),),
    'minecraft:fire_resistance': ((11, 0, 3600, 6),),
    'minecraft:long_fire_resistance': ((11, 0, 9600, 6),),
    'minecraft:swiftness': ((0, 0, 3600, 6),),
    'minecraft:long_swiftness': ((0, 0, 9600, 6),),
    'minecraft:strong_swiftness': ((0, 1, 1800, 6),),
    'minecraft:slowness': ((1, 0, 1800, 6),),
    'minecraft:long_slowness': ((1, 0, 4800, 6),),
    'minecraft:strong_slowness': ((1, 3, 400, 6),),
    'minecraft:turtle_master': ((1, 3, 400, 6), (10, 2, 400, 6)),
    'minecraft:long_turtle_master': ((1, 3, 800, 6), (10, 2, 800, 6)),
    'minecraft:strong_turtle_master': ((1, 5, 400, 6), (10, 3, 400, 6)),
    'minecraft:water_breathing': ((12, 0, 3600, 6),),
    'minecraft:long_water_breathing': ((12, 0, 9600, 6),),
    'minecraft:healing': ((5, 0, 1, 6),),
    'minecraft:strong_healing': ((5, 1, 1, 6),),
    'minecraft:harming': ((6, 0, 1, 6),),
    'minecraft:strong_harming': ((6, 1, 1, 6),),
    'minecraft:poison': ((18, 0, 900, 6),),
    'minecraft:long_poison': ((18, 0, 1800, 6),),
    'minecraft:strong_poison': ((18, 1, 432, 6),),
    'minecraft:regeneration': ((9, 0, 900, 6),),
    'minecraft:long_regeneration': ((9, 0, 1800, 6),),
    'minecraft:strong_regeneration': ((9, 1, 450, 6),),
    'minecraft:strength': ((4, 0, 3600, 6),),
    'minecraft:long_strength': ((4, 0, 9600, 6),),
    'minecraft:strong_strength': ((4, 1, 1800, 6),),
    'minecraft:weakness': ((17, 0, 1800, 6),),
    'minecraft:long_weakness': ((17, 0, 4800, 6),),
    'minecraft:luck': ((25, 0, 6000, 6),),
    'minecraft:slow_falling': ((27, 0, 1800, 6),),
    'minecraft:long_slow_falling': ((27, 0, 4800, 6),),
    'minecraft:wind_charged': ((35, 0, 3600, 6),),
    'minecraft:weaving': ((36, 0, 3600, 6),),
    'minecraft:oozing': ((37, 0, 3600, 6),),
    'minecraft:infested': ((38, 0, 3600, 6),),
}


def potion_effects(payload: bytes) -> tuple[tuple[int, int, int, int], ...]:
    """Decode (effect_id, amplifier, duration_ticks, flags) tuples from POTION_CONTENTS bytes."""
    reader = PacketReader(payload)
    base, _, count = _header(reader)
    return _read_effects(reader, base, count)


# Indexed by 26.1 mob effect ID, exported by tools/CheckPotionCloud.java.
_EFFECT_RGB = (
    0x33EBFF, 0x8BAFE0, 0xD9C043, 0x4A4217, 0xFFC700, 0xF82423, 0xA9656A, 0xFDFF84,
    0x551D4A, 0xCD5CAB, 0x9146F0, 0xFF9900, 0x98DAC0, 0xF6F6F6, 0x1F1F23, 0xC2FF66,
    0x587653, 0x484D48, 0x87A363, 0x736156, 0xF87D23, 0x2552A5, 0xF82423, 0x94A061,
    0xCEFFFF, 0x59C106, 0xC0A44D, 0xF3CFB9, 0x1DC2D1, 0x88A3BE, 0x0B6138, 0x44FF44,
    0x292721, 0x16A6A6, 0xDE4058, 0xBDC9FF, 0x78695A, 0x99FFA3, 0x8C9B8C, 0x00FFEE,
)


def cloud_contents(payload: bytes):
    """AreaEffectCloud forces full opacity even with a custom color."""
    effects, color = _colored_contents(payload)
    return effects, 0xFF000000 | (color & 0xFFFFFF)


def arrow_contents(payload: bytes):
    """Return effects and the signed VarInt for Arrow.ID_EFFECT_COLOR."""
    effects, color = _colored_contents(payload)
    if payload == b'\0\0\0\0':
        return effects, -1
    return effects, color - (1 << 32) if color >= 1 << 31 else color


def _colored_contents(payload: bytes):
    reader = PacketReader(payload)
    base, color, count = _header(reader)
    effects = _read_effects(reader, base, count)
    if color is not None:
        return effects, color
    red = green = blue = total = 0
    for effect, amp, _, flags in effects:
        if flags & 2:
            rgb = _EFFECT_RGB[effect]
            weight = amp + 1
            total += weight
            red += weight * (rgb >> 16)
            green += weight * ((rgb >> 8) & 255)
            blue += weight * (rgb & 255)
    if not total:
        return effects, 0xFF385DC6
    return effects, 0xFF000000 | (red // total << 16) | (green // total << 8) | (blue // total)


def _read_effects(reader, base, count):
    names, effect_count = potion_registry()
    out: list[tuple[int, int, int, int]] = []
    if base is not None:
        out.extend(_BASE_POTION_EFFECTS.get(names[base], ()))
    for _ in range(count):
        effect = reader.read_varint()
        if not 0 <= effect < effect_count:
            raise ProtocolError('invalid potion effect ID')
        amplifier, duration, ambient, particles, icon, hidden = _details(reader)
        flags = int(ambient) | (int(particles) << 1) | (int(icon) << 2)
        out.append((effect, amplifier, duration, flags))
        while hidden:
            hidden = _details(reader)[-1]
    return tuple(out)
