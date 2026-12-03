"""Java 26.1 sign editor and block entity updates."""
from dataclasses import dataclass

from ..buffer import ProtocolError
from ..packet import Packet, register
from ..state import Direction, State
from .gameplay import read_position, write_position


MAX_SIGN_LINE = 384


def valid_line(line):
    if not isinstance(line, str) or len(line) > MAX_SIGN_LINE:
        return False
    try:
        return len(line.encode('utf-16-le')) <= 2 * MAX_SIGN_LINE
    except UnicodeEncodeError:
        return False


@register(State.PLAY, Direction.CLIENTBOUND, 'open_sign_entity')
@dataclass(frozen=True, slots=True)
class OpenSignEditor(Packet):
    position: tuple
    front: bool

    def write(self, writer):
        write_position(writer, self.position)
        writer.write_bool(self.front)


@register(State.PLAY, Direction.SERVERBOUND, 'update_sign')
@dataclass(frozen=True, slots=True)
class UpdateSign(Packet):
    position: tuple
    front: bool
    lines: tuple

    @classmethod
    def read(cls, reader):
        pos, front = read_position(reader), reader.read_bool()
        lines = tuple(reader.read_string(MAX_SIGN_LINE) for _ in range(4))
        if not all(valid_line(line) for line in lines) or reader.remaining():
            raise ProtocolError('invalid sign update')
        return cls(pos, front, lines)

    def write(self, writer):
        if len(self.lines) != 4 or not all(valid_line(line) for line in self.lines):
            raise ValueError('signs have four lines of up to 384 UTF-16 code units')
        write_position(writer, self.position)
        writer.write_bool(self.front)
        for line in self.lines:
            writer.write_string(line)


@register(State.PLAY, Direction.CLIENTBOUND, 'tile_entity_data')
@dataclass(frozen=True, slots=True)
class BlockEntityData(Packet):
    position: tuple
    kind: int
    tag: bytes

    def __post_init__(self):
        if type(self.kind) is not int or not 0 <= self.kind <= 0x7fffffff:
            raise ValueError('invalid block entity registry ID')
        if not isinstance(self.tag, bytes) or not (self.tag == b'\0' or self.tag.startswith(b'\x0a')):
            raise ValueError('block entity tag must be an unnamed network NBT compound or TAG_End')

    def write(self, writer):
        write_position(writer, self.position)
        writer.write_varint(self.kind).write_bytes(self.tag)

    def write_chunk_row(self, writer):
        x, y, z = self.position
        writer.write_ubyte((x & 15) << 4 | (z & 15)).write_short(y)
        writer.write_varint(self.kind).write_bytes(self.tag)
