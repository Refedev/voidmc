"""Native clientbound block events, including chest lid activity."""
from dataclasses import dataclass

from ..packet import Packet, register
from ..state import Direction, State
from .gameplay import write_position


@register(State.PLAY, Direction.CLIENTBOUND, 'block_action')
@dataclass(frozen=True, slots=True)
class BlockAction(Packet):
    position: tuple
    event: int
    value: int
    block: int

    def write(self, writer):
        write_position(writer, self.position)
        writer.write_ubyte(self.event).write_ubyte(self.value).write_varint(self.block)
