"""Block-change packet selection shared by live and deferred transport."""
from .packets.gameplay import BlockUpdate, SectionBlocksUpdate


def section_packet(cx, sy, cz, records):
    if len(records) == 1:
        x, y, z, state = records[0]
        return BlockUpdate((cx*16+x, sy*16+y, cz*16+z), state)
    return SectionBlocksUpdate(cx, sy, cz, tuple(records))
