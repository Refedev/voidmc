"""The six clientbound world border codecs in Java 26.1."""
from dataclasses import dataclass

from ..packet import Packet, register
from ..state import Direction, State


@register(State.PLAY, Direction.CLIENTBOUND, 'initialize_world_border')
@dataclass(frozen=True, slots=True)
class InitializeWorldBorder(Packet):
    center: tuple[float, float]
    diameter: float
    target_diameter: float
    remaining_ticks: int
    absolute_max: int
    warning_blocks: int
    warning_ticks: int

    def write(self, writer):
        writer.write_double(self.center[0]).write_double(self.center[1])
        writer.write_double(self.diameter).write_double(self.target_diameter).write_varlong(self.remaining_ticks)
        writer.write_varint(self.absolute_max).write_varint(self.warning_blocks).write_varint(self.warning_ticks)


@register(State.PLAY, Direction.CLIENTBOUND, 'world_border_center')
@dataclass(frozen=True, slots=True)
class SetWorldBorderCenter(Packet):
    center: tuple[float, float]

    def write(self, writer):
        writer.write_double(self.center[0]).write_double(self.center[1])


@register(State.PLAY, Direction.CLIENTBOUND, 'world_border_lerp_size')
@dataclass(frozen=True, slots=True)
class LerpWorldBorderSize(Packet):
    diameter: float
    target_diameter: float
    remaining_ticks: int

    def write(self, writer):
        writer.write_double(self.diameter).write_double(self.target_diameter).write_varlong(self.remaining_ticks)


@register(State.PLAY, Direction.CLIENTBOUND, 'world_border_size')
@dataclass(frozen=True, slots=True)
class SetWorldBorderSize(Packet):
    diameter: float

    def write(self, writer):
        writer.write_double(self.diameter)


@register(State.PLAY, Direction.CLIENTBOUND, 'world_border_warning_delay')
@dataclass(frozen=True, slots=True)
class SetWorldBorderWarningDelay(Packet):
    warning_ticks: int

    def write(self, writer):
        writer.write_varint(self.warning_ticks)


@register(State.PLAY, Direction.CLIENTBOUND, 'world_border_warning_reach')
@dataclass(frozen=True, slots=True)
class SetWorldBorderWarningDistance(Packet):
    warning_blocks: int

    def write(self, writer):
        writer.write_varint(self.warning_blocks)
