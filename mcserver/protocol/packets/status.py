"""STATUS durumu: sunucu listesindeki "ping" akışı. (0x00 burada 'Status Request' demektir!)"""
from __future__ import annotations

from dataclasses import dataclass

from ..buffer import PacketReader, PacketWriter
from ..packet import Packet, register
from ..state import Direction, State


@register(State.STATUS, Direction.SERVERBOUND, "ping_start")
@dataclass(slots=True)
class StatusRequest(Packet):
    @classmethod
    def read(cls, r: PacketReader) -> "StatusRequest":
        return cls()


@register(State.STATUS, Direction.SERVERBOUND, "ping")
@dataclass(slots=True)
class PingRequest(Packet):
    payload: int

    @classmethod
    def read(cls, r: PacketReader) -> "PingRequest":
        return cls(r.read_long())


@register(State.STATUS, Direction.CLIENTBOUND, "server_info")
@dataclass(slots=True)
class StatusResponse(Packet):
    json_response: str

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.json_response)


@register(State.STATUS, Direction.CLIENTBOUND, "ping")
@dataclass(slots=True)
class PongResponse(Packet):
    payload: int

    def write(self, w: PacketWriter) -> None:
        w.write_long(self.payload)
