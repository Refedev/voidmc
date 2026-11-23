"""Independent readers for the target's light and heightmap wire fields."""
import struct

from mcserver.protocol.buffer import PacketReader


def light_layers(raw, height=384):
    reader = PacketReader(raw)
    masks = []
    count = height // 16 + 2
    for _ in range(4):
        mask = 0
        for index in range(reader.read_varint()):
            mask |= struct.unpack('>Q', reader.read_bytes(8))[0] << (64 * index)
        masks.append(mask)
    groups = []
    for present, empty in ((masks[0], masks[2]), (masks[1], masks[3])):
        if present & empty or present | empty != (1 << count) - 1:
            raise AssertionError('snapshot masks do not cover exactly the light sections')
        arrays = [reader.read_byte_array() for _ in range(reader.read_varint())]
        if len(arrays) != present.bit_count() or any(len(value) != 2048 for value in arrays):
            raise AssertionError('light mask/array length mismatch')
        iterator = iter(arrays)
        groups.append([next(iterator) if present & 1 << index else None for index in range(count)])
    if reader.remaining():
        raise AssertionError('trailing light fields, possibly obsolete trustEdges boolean')
    return groups


def level(group, x, y, z, min_y=-64):
    section, ly = divmod(y - min_y + 16, 16)
    raw = group[section]
    if raw is None:
        return 0
    index = (ly * 16 + z % 16) * 16 + x % 16
    return raw[index // 2] >> (index % 2 * 4) & 15


def heightmaps(raw, height=384):
    reader = PacketReader(raw)
    maps = {}
    bits = height.bit_length()
    per_word = 64 // bits
    for _ in range(reader.read_varint()):
        type_id = reader.read_varint()
        values = []
        length = reader.read_varint()
        if length != (256 + per_word - 1) // per_word:
            raise AssertionError('wrong padded heightmap length')
        for _ in range(length):
            word = struct.unpack('>Q', reader.read_bytes(8))[0]
            values.extend(word >> (index * bits) & (1 << bits) - 1 for index in range(per_word))
        maps[type_id] = values[:256]
    if reader.remaining():
        raise AssertionError('trailing heightmap fields')
    return maps
