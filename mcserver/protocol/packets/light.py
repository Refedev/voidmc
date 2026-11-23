"""Minecraft26.1 complete chunk-light update; fields verified from target JAR."""
from dataclasses import dataclass

from ..buffer import PacketWriter
from ..packet import Packet, register
from ..state import Direction, State


@register(State.PLAY, Direction.CLIENTBOUND, 'update_light')
@dataclass(frozen=True, slots=True)
class LightUpdate(Packet):
    chunk_x: int
    chunk_z: int
    light_data: bytes

    def cache_key(self):
        return type(self), self.chunk_x, self.chunk_z, self.light_data

    def write(self, writer: PacketWriter):
        writer.write_varint(self.chunk_x).write_varint(self.chunk_z).write_bytes(self.light_data)
