"""HANDSHAKE durumu: bağlantının ilk paketi. Sadece 1 paket vardır (id 0x00)."""
from __future__ import annotations

from dataclasses import dataclass

from ..buffer import PacketReader
from ..packet import Packet, register
from ..state import Direction, State

# Handshake'teki "next state" (intent) değerleri
INTENT_STATUS = 1
INTENT_LOGIN = 2
INTENT_TRANSFER = 3


@register(State.HANDSHAKE, Direction.SERVERBOUND, "set_protocol")
@dataclass(slots=True)
class Handshake(Packet):
    protocol_version: int
    server_address: str
    server_port: int
    intent: int

    @classmethod
    def read(cls, r: PacketReader) -> "Handshake":
        return cls(r.read_varint(), r.read_string(255), r.read_ushort(), r.read_varint())
