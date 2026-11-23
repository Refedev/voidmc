"""
CONFIGURATION durumu: Login ile Play arasındaki ara aşama (1.20.2+).
Registry'ler (dimension_type, biome, ...) ve etiketler (tags) burada gönderilir.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..buffer import PacketReader, PacketWriter
from ..nbt import Node, encode_network_nbt
from ..packet import Packet, register
from ..state import Direction, State


# ------------------------------------------------------------------ ortak: Client Information
@dataclass(slots=True)
class _ClientInformationBase(Packet):
    locale: str
    view_distance: int
    chat_flags: int
    chat_colors: bool
    skin_parts: int
    main_hand: int
    text_filtering: bool
    server_listing: bool
    particle_status: int

    @classmethod
    def read(cls, r: PacketReader):
        return cls(
            locale=r.read_string(16),
            view_distance=r.read_byte(),
            chat_flags=r.read_varint(),
            chat_colors=r.read_bool(),
            skin_parts=r.read_ubyte(),
            main_hand=r.read_varint(),
            text_filtering=r.read_bool(),
            server_listing=r.read_bool(),
            particle_status=r.read_varint(),
        )


# ------------------------------------------------------------------ istemci -> sunucu
@register(State.CONFIGURATION, Direction.SERVERBOUND, "settings")
class ConfigClientInformation(_ClientInformationBase):
    __slots__ = ()


@register(State.CONFIGURATION, Direction.SERVERBOUND, "custom_payload")
@dataclass(slots=True)
class ConfigPluginMessage(Packet):
    channel: str
    data: bytes

    @classmethod
    def read(cls, r: PacketReader) -> "ConfigPluginMessage":
        return cls(r.read_string(32767), r.read_rest())

    def describe(self, limit: int = 220) -> str:
        return f"ConfigPluginMessage(channel={self.channel!r}, data={self.data[:60]!r})"


@register(State.CONFIGURATION, Direction.SERVERBOUND, "finish_configuration")
@dataclass(slots=True)
class ConfigFinishAck(Packet):
    """İstemcinin 'yapılandırmayı bitirdim' onayı. Bundan sonra PLAY durumuna geçilir."""

    @classmethod
    def read(cls, r: PacketReader) -> "ConfigFinishAck":
        return cls()


@register(State.CONFIGURATION, Direction.SERVERBOUND, "keep_alive")
@dataclass(slots=True)
class ConfigKeepAliveResponse(Packet):
    keep_alive_id: int

    @classmethod
    def read(cls, r: PacketReader) -> "ConfigKeepAliveResponse":
        return cls(r.read_long())


@register(State.CONFIGURATION, Direction.SERVERBOUND, "pong")
@dataclass(slots=True)
class ConfigPong(Packet):
    id: int

    @classmethod
    def read(cls, r: PacketReader) -> "ConfigPong":
        return cls(r.read_int())


# ------------------------------------------------------------------ sunucu -> istemci
@register(State.CONFIGURATION, Direction.CLIENTBOUND, "custom_payload")
@dataclass(slots=True)
class ConfigSendPluginMessage(Packet):
    channel: str
    data: bytes

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.channel)
        w.write_bytes(self.data)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "disconnect")
@dataclass(slots=True)
class ConfigDisconnect(Packet):
    reason: Node  # NBT metin bileşeni

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(self.reason))


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "feature_flags")
@dataclass(slots=True)
class FeatureFlags(Packet):
    features: list[str]

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.features))
        for f in self.features:
            w.write_string(f)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "registry_data")
@dataclass(slots=True)
class RegistryData(Packet):
    registry_id: str
    #: (giriş anahtarı, önceden kodlanmış NBT bayt'ları | None)
    entries: list[tuple[str, bytes | None]] = field(default_factory=list)

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.registry_id)
        w.write_varint(len(self.entries))
        for key, nbt_bytes in self.entries:
            w.write_string(key)
            w.write_bool(nbt_bytes is not None)
            if nbt_bytes is not None:
                w.write_bytes(nbt_bytes)

    def describe(self, limit: int = 220) -> str:
        size = sum(len(b) for _, b in self.entries if b)
        return f"RegistryData(registry={self.registry_id}, entries={len(self.entries)}, nbt_bytes={size})"


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "tags")
@dataclass(slots=True)
class UpdateTags(Packet):
    #: registry_id -> {etiket_adı: [giriş ID'leri]}
    tags: dict[str, dict[str, list[int]]]

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.tags))
        for registry_id, tag_map in self.tags.items():
            w.write_string(registry_id)
            w.write_varint(len(tag_map))
            for tag_name, ids in tag_map.items():
                w.write_string(tag_name)
                w.write_varint(len(ids))
                for i in ids:
                    w.write_varint(i)

    def describe(self, limit: int = 220) -> str:
        n = sum(len(m) for m in self.tags.values())
        return f"UpdateTags(registries={len(self.tags)}, tags={n})"


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "finish_configuration")
@dataclass(slots=True)
class ConfigFinish(Packet):
    """Sunucunun 'yapılandırma bitti' paketi. İstemci ConfigFinishAck ile cevap verir."""

    def write(self, w: PacketWriter) -> None:
        pass


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "keep_alive")
@dataclass(slots=True)
class ConfigKeepAlive(Packet):
    keep_alive_id: int
    LOG_LEVEL = logging.DEBUG

    def write(self, w: PacketWriter) -> None:
        w.write_long(self.keep_alive_id)
