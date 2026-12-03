"""
PLAY durumu: oyunun kendisi. Burada sadece "void dünyasına katılmak" için gereken paketler var.
Alan sıraları minecraft-data'daki 26.1 (protokol 775) tanımlarına göre yazılmıştır.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ..buffer import PacketReader, PacketWriter
from ..nbt import Node, encode_network_nbt
from ..packet import Packet, register
from ..state import Direction, State
from .configuration import _ClientInformationBase

TRACE = 5  # log.py ile aynı değer (döngüsel import olmasın diye burada tekrar)

# Game Event (game_state_change) sebepleri
GAME_EVENT_START_RAINING = 1
GAME_EVENT_STOP_RAINING = 2
GAME_EVENT_CHANGE_GAME_MODE = 3
GAME_EVENT_WIN_GAME = 4
GAME_EVENT_RAIN_LEVEL_CHANGE = 7
GAME_EVENT_THUNDER_LEVEL_CHANGE = 8
GAME_EVENT_LEVEL_CHUNKS_LOAD_START = 13


# ============================================================================ istemci -> sunucu
@register(State.PLAY, Direction.SERVERBOUND, "teleport_confirm")
@dataclass(slots=True)
class ConfirmTeleportation(Packet):
    teleport_id: int

    @classmethod
    def read(cls, r: PacketReader) -> "ConfirmTeleportation":
        return cls(r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "settings")
class PlayClientInformation(_ClientInformationBase):
    __slots__ = ()


@register(State.PLAY, Direction.SERVERBOUND, "keep_alive")
@dataclass(slots=True)
class KeepAliveResponse(Packet):
    keep_alive_id: int

    @classmethod
    def read(cls, r: PacketReader) -> "KeepAliveResponse":
        return cls(r.read_long())


@register(State.PLAY, Direction.SERVERBOUND, "position")
@dataclass(slots=True)
class SetPlayerPosition(Packet):
    LOG_LEVEL = TRACE
    x: float
    y: float
    z: float
    flags: int  # bit0 = onGround, bit1 = yatay çarpışma

    @classmethod
    def read(cls, r: PacketReader) -> "SetPlayerPosition":
        return cls(r.read_double(), r.read_double(), r.read_double(), r.read_ubyte())


@register(State.PLAY, Direction.SERVERBOUND, "position_look")
@dataclass(slots=True)
class SetPlayerPositionAndRotation(Packet):
    LOG_LEVEL = TRACE
    x: float
    y: float
    z: float
    yaw: float
    pitch: float
    flags: int

    @classmethod
    def read(cls, r: PacketReader) -> "SetPlayerPositionAndRotation":
        return cls(r.read_double(), r.read_double(), r.read_double(), r.read_float(), r.read_float(), r.read_ubyte())


@register(State.PLAY, Direction.SERVERBOUND, "look")
@dataclass(slots=True)
class SetPlayerRotation(Packet):
    LOG_LEVEL = TRACE
    yaw: float
    pitch: float
    flags: int

    @classmethod
    def read(cls, r: PacketReader) -> "SetPlayerRotation":
        return cls(r.read_float(), r.read_float(), r.read_ubyte())


@register(State.PLAY, Direction.SERVERBOUND, "flying")
@dataclass(slots=True)
class SetPlayerOnGround(Packet):
    LOG_LEVEL = TRACE
    flags: int

    @classmethod
    def read(cls, r: PacketReader) -> "SetPlayerOnGround":
        return cls(r.read_ubyte())


@register(State.PLAY, Direction.SERVERBOUND, "chunk_batch_received")
@dataclass(slots=True)
class ChunkBatchReceived(Packet):
    chunks_per_tick: float

    @classmethod
    def read(cls, r: PacketReader) -> "ChunkBatchReceived":
        return cls(r.read_float())


@register(State.PLAY, Direction.SERVERBOUND, "tick_end")
@dataclass(frozen=True,slots=True)
class ClientTickEnd(Packet):
    """Her client tick'inde (saniyede 20 kez) gelir; çok gürültülü olduğu için TRACE."""

    LOG_LEVEL = TRACE

    @classmethod
    def read(cls, r: PacketReader) -> "ClientTickEnd":
        return _CLIENT_TICK_END


_CLIENT_TICK_END=ClientTickEnd()


@register(State.PLAY, Direction.SERVERBOUND, "player_loaded")
@dataclass(slots=True)
class PlayerLoaded(Packet):
    @classmethod
    def read(cls, r: PacketReader) -> "PlayerLoaded":
        return cls()


@register(State.PLAY, Direction.SERVERBOUND, "configuration_acknowledged")
@dataclass(slots=True)
class PlayConfigurationAcknowledged(Packet):
    @classmethod
    def read(cls, r: PacketReader) -> "PlayConfigurationAcknowledged":
        return cls()


@register(State.PLAY, Direction.SERVERBOUND, "custom_payload")
@dataclass(slots=True)
class PlayPluginMessage(Packet):
    channel: str
    data: bytes

    @classmethod
    def read(cls, r: PacketReader) -> "PlayPluginMessage":
        return cls(r.read_string(32767), r.read_rest())

    def describe(self, limit: int = 220) -> str:
        return f"PlayPluginMessage(channel={self.channel!r}, data={self.data[:60]!r})"


@register(State.PLAY, Direction.SERVERBOUND, "chat_message")
@dataclass(slots=True)
class ChatMessage(Packet):
    message: str
    timestamp: int
    salt: int
    signature: bytes | None
    offset: int
    acknowledged: bytes
    checksum: int

    @classmethod
    def read(cls, r: PacketReader) -> "ChatMessage":
        message = r.read_string(256)
        timestamp = r.read_long()
        salt = r.read_long()
        signature = r.read_bytes(256) if r.read_bool() else None
        offset = r.read_varint()
        acknowledged = r.read_bytes(3)
        checksum = r.read_ubyte()
        return cls(message, timestamp, salt, signature, offset, acknowledged, checksum)


@register(State.PLAY, Direction.SERVERBOUND, "chat_command")
@dataclass(slots=True)
class ChatCommand(Packet):
    command: str

    @classmethod
    def read(cls, r: PacketReader) -> "ChatCommand":
        return cls(r.read_string(32767))


@register(State.PLAY, Direction.SERVERBOUND, "chat_command_signed")
@dataclass(slots=True)
class ChatCommandSigned(Packet):
    command: str

    @classmethod
    def read(cls, r: PacketReader) -> "ChatCommandSigned":
        command = r.read_string(32767)
        r.read_rest()
        return cls(command)


@register(State.PLAY, Direction.SERVERBOUND, "change_gamemode")
@dataclass(slots=True)
class ChangeGameMode(Packet):
    game_mode: int

    @classmethod
    def read(cls, r: PacketReader) -> "ChangeGameMode":
        return cls(r.read_varint())


# ============================================================================ sunucu -> istemci
@register(State.PLAY, Direction.CLIENTBOUND, "login")
@dataclass(slots=True)
class JoinGame(Packet):
    """Play durumunun ilk paketi (adı 'Login (play)'). 0x31 -- Login durumundaki 0x02 ile karışmasın."""

    entity_id: int
    is_hardcore: bool
    dimension_names: list[str]
    max_players: int
    view_distance: int
    simulation_distance: int
    reduced_debug_info: bool
    enable_respawn_screen: bool
    do_limited_crafting: bool
    # --- SpawnInfo
    dimension_type_id: int  # 'minecraft:dimension_type' registry'sindeki indeks
    dimension_name: str
    hashed_seed: int
    game_mode: int
    previous_game_mode: int  # 255 = yok
    is_debug: bool
    is_flat: bool
    portal_cooldown: int
    sea_level: int
    enforces_secure_chat: bool

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.entity_id)
        w.write_bool(self.is_hardcore)
        w.write_varint(len(self.dimension_names))
        for name in self.dimension_names:
            w.write_string(name)
        w.write_varint(self.max_players)
        w.write_varint(self.view_distance)
        w.write_varint(self.simulation_distance)
        w.write_bool(self.reduced_debug_info)
        w.write_bool(self.enable_respawn_screen)
        w.write_bool(self.do_limited_crafting)
        # SpawnInfo
        w.write_varint(self.dimension_type_id)
        w.write_string(self.dimension_name)
        w.write_long(self.hashed_seed)
        w.write_byte(self.game_mode)
        w.write_ubyte(self.previous_game_mode)
        w.write_bool(self.is_debug)
        w.write_bool(self.is_flat)
        w.write_bool(False)  # death location yok
        w.write_varint(self.portal_cooldown)
        w.write_varint(self.sea_level)
        w.write_bool(self.enforces_secure_chat)


@register(State.PLAY, Direction.CLIENTBOUND, "abilities")
@dataclass(slots=True)
class PlayerAbilities(Packet):
    FLAG_INVULNERABLE = 0x01
    FLAG_FLYING = 0x02
    FLAG_ALLOW_FLYING = 0x04
    FLAG_CREATIVE = 0x08

    flags: int
    flying_speed: float = 0.05
    walking_speed: float = 0.1

    def write(self, w: PacketWriter) -> None:
        w.write_byte(self.flags)
        w.write_float(self.flying_speed)
        w.write_float(self.walking_speed)


@register(State.PLAY, Direction.CLIENTBOUND, "update_time")
@dataclass(slots=True)
class UpdateTime(Packet):
    """26.1'de gün saati 'world clock' registry'sine bağlı. clock_id = world_clock registry indeksi."""

    world_age: int
    clock_id: int | None
    total_ticks: int
    partial_tick: float = 0.0
    rate: float = 1.0  # 0.0 = zaman donuk

    def write(self, w: PacketWriter) -> None:
        w.write_long(self.world_age)
        w.write_varint(0 if self.clock_id is None else 1)
        if self.clock_id is None:return
        w.write_varint(self.clock_id)
        w.write_varlong(self.total_ticks)
        w.write_float(self.partial_tick)
        w.write_float(self.rate)


@register(State.PLAY, Direction.CLIENTBOUND, "position")
@dataclass(slots=True)
class SynchronizePlayerPosition(Packet):
    """Oyuncuyu ışınlar. İstemci ConfirmTeleportation(teleport_id) ile onaylar."""

    teleport_id: int
    x: float
    y: float
    z: float
    dx: float = 0.0
    dy: float = 0.0
    dz: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    flags: int = 0  # 0 = tüm değerler mutlak

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.teleport_id)
        w.write_double(self.x)
        w.write_double(self.y)
        w.write_double(self.z)
        w.write_double(self.dx)
        w.write_double(self.dy)
        w.write_double(self.dz)
        w.write_float(self.yaw)
        w.write_float(self.pitch)
        w.write_uint(self.flags)


@register(State.PLAY, Direction.CLIENTBOUND, "game_state_change")
@dataclass(slots=True)
class GameEvent(Packet):
    event: int
    value: float = 0.0

    def write(self, w: PacketWriter) -> None:
        w.write_ubyte(self.event)
        w.write_float(self.value)


@register(State.PLAY, Direction.CLIENTBOUND, "update_view_position")
@dataclass(slots=True)
class SetCenterChunk(Packet):
    chunk_x: int
    chunk_z: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.chunk_x)
        w.write_varint(self.chunk_z)


@register(State.PLAY, Direction.CLIENTBOUND, "chunk_batch_start")
@dataclass(slots=True)
class ChunkBatchStart(Packet):
    def write(self, w: PacketWriter) -> None:
        pass


@register(State.PLAY, Direction.CLIENTBOUND, "chunk_batch_finished")
@dataclass(slots=True)
class ChunkBatchFinished(Packet):
    batch_size: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.batch_size)


@register(State.PLAY, Direction.CLIENTBOUND, "map_chunk")
@dataclass(slots=True)
class ChunkDataAndLight(Packet):
    """
    Bir chunk sütunu + ışık verisi.
    `section_data` : tüm bölümlerin (blok + biyom) ham baytları
    `light_data`   : önceden kodlanmış 4 maske + sky/block light dizileri
    """

    LOG_LEVEL = logging.DEBUG
    chunk_x: int
    chunk_z: int
    section_data: bytes
    light_data: bytes
    heightmaps: bytes = b'\0'
    block_entities: bytes = b'\0'

    def cache_key(self):
        return (type(self), self.chunk_x, self.chunk_z, self.section_data, self.light_data,
                self.heightmaps, self.block_entities)

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.chunk_x)
        w.write_int(self.chunk_z)
        w.write_bytes(self.heightmaps)
        w.write_byte_array(self.section_data)
        w.write_bytes(self.block_entities)
        w.write_bytes(self.light_data)

    def describe(self, limit: int = 220) -> str:
        return (
            f"ChunkDataAndLight(x={self.chunk_x}, z={self.chunk_z}, "
            f"sections={len(self.section_data)}B, light={len(self.light_data)}B)"
        )


MAX_CHUNK_BIOME_ROWS = 64
MAX_CHUNK_BIOME_BYTES = 2 * 1024 * 1024


def packed_chunk_position(x, z):
    if any(type(axis) is not int or not -(1 << 31) <= axis < (1 << 31) for axis in (x, z)):
        raise ValueError("signed 32-bit chunk coordinates required")
    return ((z & 0xffffffff) << 32) | (x & 0xffffffff)


@register(State.PLAY, Direction.CLIENTBOUND, "chunk_biomes")
@dataclass(slots=True)
class ChunkBiomes(Packet):
    """ChunkPos and concatenated biome palettes, without block or light data."""

    chunks: tuple[tuple[int, int, bytes], ...]

    def write(self, w):
        if len(self.chunks) > MAX_CHUNK_BIOME_ROWS:
            raise ValueError("too many chunks in biome update")
        start = len(w.buf)
        w.write_varint(len(self.chunks))
        for x, z, palettes in self.chunks:
            if type(palettes) is not bytes:
                raise ValueError("biome update payload must be immutable bytes")
            # Include the packed position, maximum VarInt length and frame tags.
            if len(w.buf) - start + 8 + 5 + len(palettes) + 2 >= MAX_CHUNK_BIOME_BYTES:
                raise ValueError("biome update payload too large")
            w.write_ulong(packed_chunk_position(x, z)).write_byte_array(palettes)


@register(State.PLAY, Direction.CLIENTBOUND, "unload_chunk")
@dataclass(slots=True)
class UnloadChunk(Packet):
    chunk_x: int
    chunk_z: int

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.chunk_z)  # DİKKAT: protokolde önce Z, sonra X
        w.write_int(self.chunk_x)


@register(State.PLAY, Direction.CLIENTBOUND, "keep_alive")
@dataclass(slots=True)
class KeepAlive(Packet):
    keep_alive_id: int

    def write(self, w: PacketWriter) -> None:
        w.write_long(self.keep_alive_id)


@register(State.PLAY, Direction.CLIENTBOUND, "system_chat")
@dataclass(slots=True)
class SystemChat(Packet):
    content: Node  # NBT metin bileşeni
    overlay: bool = False  # True = action bar

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(self.content))
        w.write_bool(self.overlay)


@register(State.PLAY, Direction.CLIENTBOUND, "kick_disconnect")
@dataclass(slots=True)
class PlayDisconnect(Packet):
    reason: Node  # NBT metin bileşeni

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(self.reason))
