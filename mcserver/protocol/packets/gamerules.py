"""Native play packets for the 26.1 game rule editor."""
from dataclasses import dataclass
import re

from ..buffer import ProtocolError
from ..packet import Packet, register
from ..state import Direction, State


MAX_RULE_ROWS = 64
MAX_RULE_ID = 128
MAX_RULE_VALUE = 32
_IDENTIFIER = re.compile(r'(?:[a-z0-9_.-]*:)?[a-z0-9/._-]+')


def _valid_row(name, value):
    return (isinstance(name, str) and len(name) <= MAX_RULE_ID and _IDENTIFIER.fullmatch(name) is not None
            and isinstance(value, str) and len(value) <= MAX_RULE_VALUE)


def _write_rows(writer, rows):
    if len(rows) > MAX_RULE_ROWS:
        raise ValueError('too many game rule rows')
    writer.write_varint(len(rows))
    for name, value in rows:
        if not _valid_row(name, value):
            raise ValueError('invalid game rule row')
        writer.write_string(name).write_string(value)


@register(State.PLAY, Direction.CLIENTBOUND, 'game_rule_values')
@dataclass(frozen=True, slots=True)
class GameRuleValues(Packet):
    rows: tuple[tuple[str, str], ...]

    def write(self, writer):
        _write_rows(writer, self.rows)


@register(State.PLAY, Direction.SERVERBOUND, 'set_game_rule')
@dataclass(frozen=True, slots=True)
class SetGameRule(Packet):
    rows: tuple[tuple[str, str], ...]

    @classmethod
    def read(cls, reader):
        count = reader.read_varint()
        if not 0 <= count <= MAX_RULE_ROWS:
            raise ProtocolError('invalid game rule count')
        rows = []
        for _ in range(count):
            name, value = reader.read_string(MAX_RULE_ID), reader.read_string(MAX_RULE_VALUE)
            if not _valid_row(name, value):
                raise ProtocolError('invalid game rule row')
            rows.append((name, value))
        return cls(tuple(rows))

    def write(self, writer):
        _write_rows(writer, self.rows)
