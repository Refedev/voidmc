"""Play-state AwardStats packet for Java 26.1."""
from dataclasses import dataclass

from ...statistics import MAX_STATISTIC, statistics_data
from ..packet import Packet, register
from ..state import Direction, State


@register(State.PLAY, Direction.CLIENTBOUND, 'statistics')
@dataclass(frozen=True, slots=True)
class Statistics(Packet):
    rows: tuple[tuple[int, int, int], ...]

    def write(self, writer):
        data = statistics_data()
        if len(self.rows) > data.rows:
            raise ValueError('too many statistic rows')
        writer.write_varint(len(self.rows))
        for category, value, total in self.rows:
            if not data.valid_ids(category, value) or type(total) is not int or not 0 <= total <= MAX_STATISTIC:
                raise ValueError('invalid statistic row')
            writer.write_varint(category).write_varint(value).write_varint(total)
