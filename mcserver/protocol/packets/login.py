"""LOGIN durumu. (0x00 burada 'Login Start' demektir -- Status'taki 0x00 ile ilgisi yok!)"""
from __future__ import annotations

import uuid as uuid_lib
from dataclasses import dataclass, field

from ..buffer import PacketReader, PacketWriter
from ..packet import Packet, register
from ..state import Direction, State


# ------------------------------------------------------------------ istemci -> sunucu
@register(State.LOGIN, Direction.SERVERBOUND, "login_start")
@dataclass(slots=True)
class LoginStart(Packet):
    username: str
    uuid: uuid_lib.UUID

    @classmethod
    def read(cls, r: PacketReader) -> "LoginStart":
        return cls(r.read_string(16), r.read_uuid())


@register(State.LOGIN, Direction.SERVERBOUND, "login_acknowledged")
@dataclass(slots=True)
class LoginAcknowledged(Packet):
    @classmethod
    def read(cls, r: PacketReader) -> "LoginAcknowledged":
        return cls()


@register(State.LOGIN, Direction.SERVERBOUND, "login_plugin_response")
@dataclass(slots=True)
class LoginPluginResponse(Packet):
    message_id: int
    data: bytes | None

    @classmethod
    def read(cls, r: PacketReader) -> "LoginPluginResponse":
        message_id = r.read_varint()
        data = r.read_rest() if r.read_bool() else None
        return cls(message_id, data)


# ------------------------------------------------------------------ sunucu -> istemci
@register(State.LOGIN, Direction.CLIENTBOUND, "disconnect")
@dataclass(slots=True)
class LoginDisconnect(Packet):
    """Login sırasında kopma sebebi JSON metin bileşeni STRING'idir (Play'deki gibi NBT değil)."""

    reason_json: str

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.reason_json)


@register(State.LOGIN, Direction.CLIENTBOUND, "compress")
@dataclass(slots=True)
class SetCompression(Packet):
    threshold: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.threshold)


@register(State.LOGIN, Direction.CLIENTBOUND, "login_plugin_request")
@dataclass(slots=True)
class LoginPluginRequest(Packet):
    message_id: int
    channel: str
    data: bytes = b""

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.message_id)
        w.write_string(self.channel)
        w.write_bytes(self.data)


@dataclass(slots=True)
class ProfileProperty:
    name: str
    value: str
    signature: str | None = None


@register(State.LOGIN, Direction.CLIENTBOUND, "success")
@dataclass(slots=True)
class LoginSuccess(Packet):
    uuid: uuid_lib.UUID
    username: str
    properties: list[ProfileProperty] = field(default_factory=list)

    def write(self, w: PacketWriter) -> None:
        w.write_uuid(self.uuid)
        w.write_string(self.username)
        w.write_varint(len(self.properties))
        for p in self.properties:
            w.write_string(p.name)
            w.write_string(p.value)
            w.write_bool(p.signature is not None)
            if p.signature is not None:
                w.write_string(p.signature)
