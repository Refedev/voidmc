"""Filter the precompiled 26.1 recipe catalogs without materializing recipes."""
from array import array
from functools import lru_cache

from ..protocol.buffer import PacketReader

BATCH_SIZE = 64  # build_crafting_data.py and build_processing_data.py
HIGHLIGHT = 2  # ClientboundRecipeBookAddPacket.Entry.highlight()


def first_id(data):
    return data.metadata.get('display_offset', 0)


def catalog_mask(data):
    return ((1 << data.metadata['recipes']) - 1) << first_id(data)


@lru_cache(maxsize=24)
def _offsets(data, batch):
    """Index only batches needing edits. All players share the byte offsets."""
    body = data.book.get(batch)
    reader = PacketReader(body)
    count = reader.read_varint()
    start = BATCH_SIZE * batch
    if count != min(BATCH_SIZE, data.metadata['recipes'] - start):
        raise ValueError('invalid recipe batch size')
    offsets = array('I', [reader.pos])
    for index in range(start, start + count):
        if reader.read_varint() != first_id(data) + index:
            raise ValueError('invalid recipe display order')
        lo, hi = data.displays.bounds(index)
        reader.pos += hi - lo
        reader.read_varint()  # optional group
        reader.read_varint()  # category
        if reader.read_bool():
            for _ in range(reader.read_varint()):
                size = reader.read_varint()
                if size == 0:
                    reader.read_string()
                else:
                    for _ in range(size - 1):
                        reader.read_varint()
        reader.read_ubyte()  # flags
        offsets.append(reader.pos)
    if reader.remaining() != 1:
        raise ValueError('invalid recipe batch tail')
    return offsets


def batches(data, selected=None):
    """Yield display base, bank index, available and selected local masks."""
    for batch in range(data.book.count):
        index = BATCH_SIZE * batch
        base = first_id(data) + index
        full = (1 << min(BATCH_SIZE, data.metadata['recipes'] - index)) - 1
        mask = full if selected is None else full & (selected >> base)
        if mask:
            yield base, batch, full, mask


def additions(data, selected, highlights, reset):
    for base, batch, full, mask in batches(data, selected):
        flags = (highlights >> base) & mask
        body = data.book.get(batch)
        if mask == full and not flags:
            yield body if body[-1] == reset else body[:-1] + bytes((reset,))
        else:
            offsets = _offsets(data, batch)
            view = memoryview(body)
            out = bytearray((mask.bit_count(),))  # at most 64, one VarInt byte
            while mask:
                bit = mask & -mask
                i = bit.bit_length() - 1
                out.extend(view[offsets[i]:offsets[i + 1]])
                if flags & bit:
                    out[-1] |= HIGHLIGHT
                mask ^= bit
            out.append(reset)
            yield bytes(out)
        reset = False
