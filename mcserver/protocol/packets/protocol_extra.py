"""Extended Minecraft 26.1 (protocol 775) wire codecs across Login, Configuration & Play."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from ..buffer import PacketReader, PacketWriter, ProtocolError
from ..nbt import Node, encode_network_nbt
from ..packet import Packet, register
from ..state import Direction, State
from .gameplay import ItemStack, limited_count, read_position, write_slot
from .hud import coerce_text_node

TRACE = 5


def _read_bounded_bytes(r: PacketReader, limit: int = 32768) -> bytes:
    n = r.read_varint()
    if n < 0 or n > limit:
        raise ProtocolError(f"byte array length out of bounds: {n}")
    return r.read_bytes(n)


# ===================================================================== LOGIN
@register(State.LOGIN, Direction.CLIENTBOUND, "cookie_request")
@dataclass(frozen=True, slots=True)
class LoginCookieRequest(Packet):
    cookie: str

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.cookie)


@register(State.LOGIN, Direction.SERVERBOUND, "cookie_response")
@dataclass(frozen=True, slots=True)
class LoginCookieResponse(Packet):
    key: str
    value: bytes | None = None

    @classmethod
    def read(cls, r: PacketReader) -> "LoginCookieResponse":
        key = r.read_string(32767)
        value = _read_bounded_bytes(r, 5120) if r.read_bool() else None
        return cls(key, value)


# ===================================================================== CONFIGURATION
@register(State.CONFIGURATION, Direction.SERVERBOUND, "cookie_response")
@dataclass(frozen=True, slots=True)
class ConfigCookieResponse(Packet):
    key: str
    value: bytes | None = None

    @classmethod
    def read(cls, r: PacketReader) -> "ConfigCookieResponse":
        key = r.read_string(32767)
        value = _read_bounded_bytes(r, 5120) if r.read_bool() else None
        return cls(key, value)


@register(State.CONFIGURATION, Direction.SERVERBOUND, "resource_pack_receive")
@dataclass(frozen=True, slots=True)
class ConfigResourcePackStatus(Packet):
    uuid: UUID
    result: int

    @classmethod
    def read(cls, r: PacketReader) -> "ConfigResourcePackStatus":
        return cls(r.read_uuid(), r.read_varint())


@register(State.CONFIGURATION, Direction.SERVERBOUND, "select_known_packs")
@dataclass(frozen=True, slots=True)
class ClientKnownPacks(Packet):
    packs: tuple[tuple[str, str, str], ...]

    @classmethod
    def read(cls, r: PacketReader) -> "ClientKnownPacks":
        count = limited_count(r, 64)
        packs = tuple(
            (r.read_string(32767), r.read_string(32767), r.read_string(32767))
            for _ in range(count)
        )
        return cls(packs)


@register(State.CONFIGURATION, Direction.SERVERBOUND, "accept_code_of_conduct")
@dataclass(frozen=True, slots=True)
class AcceptCodeOfConduct(Packet):
    @classmethod
    def read(cls, r: PacketReader) -> "AcceptCodeOfConduct":
        return cls()


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "cookie_request")
@dataclass(frozen=True, slots=True)
class ConfigCookieRequest(Packet):
    cookie: str

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.cookie)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "ping")
@dataclass(frozen=True, slots=True)
class ConfigPing(Packet):
    id: int

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.id)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "reset_chat")
@dataclass(frozen=True, slots=True)
class ResetChat(Packet):
    def write(self, w: PacketWriter) -> None:
        pass


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "remove_resource_pack")
@dataclass(frozen=True, slots=True)
class ConfigRemoveResourcePack(Packet):
    uuid: UUID | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_bool(self.uuid is not None)
        if self.uuid is not None:
            w.write_uuid(self.uuid)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "add_resource_pack")
@dataclass(frozen=True, slots=True)
class ConfigAddResourcePack(Packet):
    uuid: UUID
    url: str
    hash: str = ""
    forced: bool = False
    prompt: Node | str | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_uuid(self.uuid)
        w.write_string(self.url)
        w.write_string(self.hash)
        w.write_bool(self.forced)
        w.write_bool(self.prompt is not None)
        if self.prompt is not None:
            w.write_bytes(encode_network_nbt(coerce_text_node(self.prompt)))


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "store_cookie")
@dataclass(frozen=True, slots=True)
class ConfigStoreCookie(Packet):
    key: str
    value: bytes

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.key)
        w.write_byte_array(self.value)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "transfer")
@dataclass(frozen=True, slots=True)
class ConfigTransfer(Packet):
    host: str
    port: int = 25565

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.host)
        w.write_varint(self.port)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "select_known_packs")
@dataclass(frozen=True, slots=True)
class SelectKnownPacks(Packet):
    packs: tuple[tuple[str, str, str], ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.packs))
        for namespace, pack_id, version in self.packs:
            w.write_string(namespace).write_string(pack_id).write_string(version)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "custom_report_details")
@dataclass(frozen=True, slots=True)
class ConfigCustomReportDetails(Packet):
    details: tuple[tuple[str, str], ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.details))
        for key, value in self.details:
            w.write_string(key).write_string(value)


@register(State.CONFIGURATION, Direction.CLIENTBOUND, "server_links")
@dataclass(frozen=True, slots=True)
class ConfigServerLinks(Packet):
    links: tuple[tuple[int | Node | str, str], ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.links))
        for label, url in self.links:
            if isinstance(label, int):
                w.write_bool(True).write_varint(label).write_string(url)
            else:
                w.write_bool(False).write_bytes(encode_network_nbt(coerce_text_node(label))).write_string(url)


# ===================================================================== PLAY (SERVERBOUND)
@register(State.PLAY, Direction.SERVERBOUND, "query_block_nbt")
@dataclass(frozen=True, slots=True)
class QueryBlockNbt(Packet):
    transaction_id: int
    location: tuple[int, int, int]

    @classmethod
    def read(cls, r: PacketReader) -> "QueryBlockNbt":
        return cls(r.read_varint(), read_position(r))


@register(State.PLAY, Direction.SERVERBOUND, "select_bundle_item")
@dataclass(frozen=True, slots=True)
class SelectBundleItem(Packet):
    slot_id: int
    selected_index: int

    @classmethod
    def read(cls, r: PacketReader) -> "SelectBundleItem":
        return cls(r.read_varint(), r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "set_difficulty")
@dataclass(frozen=True, slots=True)
class SetDifficulty(Packet):
    difficulty: int

    @classmethod
    def read(cls, r: PacketReader) -> "SetDifficulty":
        return cls(r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "message_acknowledgement")
@dataclass(frozen=True, slots=True)
class MessageAcknowledgement(Packet):
    LOG_LEVEL = TRACE
    count: int

    @classmethod
    def read(cls, r: PacketReader) -> "MessageAcknowledgement":
        return cls(r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "chat_session_update")
@dataclass(frozen=True, slots=True)
class ChatSessionUpdate(Packet):
    session_uuid: UUID
    expire_time: int
    public_key: bytes
    signature: bytes

    @classmethod
    def read(cls, r: PacketReader) -> "ChatSessionUpdate":
        return cls(
            r.read_uuid(),
            r.read_long(),
            _read_bounded_bytes(r, 512),
            _read_bounded_bytes(r, 4096),
        )


@register(State.PLAY, Direction.SERVERBOUND, "set_slot_state")
@dataclass(frozen=True, slots=True)
class SetSlotState(Packet):
    slot_id: int
    window_id: int
    state: bool

    @classmethod
    def read(cls, r: PacketReader) -> "SetSlotState":
        return cls(r.read_varint(), r.read_varint(), r.read_bool())


@register(State.PLAY, Direction.SERVERBOUND, "cookie_response")
@dataclass(frozen=True, slots=True)
class PlayCookieResponse(Packet):
    key: str
    value: bytes | None = None

    @classmethod
    def read(cls, r: PacketReader) -> "PlayCookieResponse":
        key = r.read_string(32767)
        value = _read_bounded_bytes(r, 5120) if r.read_bool() else None
        return cls(key, value)


@register(State.PLAY, Direction.SERVERBOUND, "edit_book")
@dataclass(frozen=True, slots=True)
class EditBook(Packet):
    hand: int
    pages: tuple[str, ...]
    title: str | None = None

    @classmethod
    def read(cls, r: PacketReader) -> "EditBook":
        hand = r.read_varint()
        count = limited_count(r, 200)
        pages = tuple(r.read_string(1024) for _ in range(count))
        title = r.read_string(128) if r.read_bool() else None
        return cls(hand, pages, title)


@register(State.PLAY, Direction.SERVERBOUND, "query_entity_nbt")
@dataclass(frozen=True, slots=True)
class QueryEntityNbt(Packet):
    transaction_id: int
    entity_id: int

    @classmethod
    def read(cls, r: PacketReader) -> "QueryEntityNbt":
        return cls(r.read_varint(), r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "lock_difficulty")
@dataclass(frozen=True, slots=True)
class LockDifficulty(Packet):
    locked: bool

    @classmethod
    def read(cls, r: PacketReader) -> "LockDifficulty":
        return cls(r.read_bool())


@register(State.PLAY, Direction.SERVERBOUND, "ping_request")
@dataclass(frozen=True, slots=True)
class PingRequest(Packet):
    LOG_LEVEL = TRACE
    id: int

    @classmethod
    def read(cls, r: PacketReader) -> "PingRequest":
        return cls(r.read_long())


@register(State.PLAY, Direction.SERVERBOUND, "pong")
@dataclass(frozen=True, slots=True)
class PlayPong(Packet):
    LOG_LEVEL = TRACE
    id: int

    @classmethod
    def read(cls, r: PacketReader) -> "PlayPong":
        return cls(r.read_int())


@register(State.PLAY, Direction.SERVERBOUND, "resource_pack_receive")
@dataclass(frozen=True, slots=True)
class PlayResourcePackStatus(Packet):
    uuid: UUID
    result: int

    @classmethod
    def read(cls, r: PacketReader) -> "PlayResourcePackStatus":
        return cls(r.read_uuid(), r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "select_trade")
@dataclass(frozen=True, slots=True)
class SelectTrade(Packet):
    slot: int

    @classmethod
    def read(cls, r: PacketReader) -> "SelectTrade":
        return cls(r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "set_beacon_effect")
@dataclass(frozen=True, slots=True)
class SetBeaconEffect(Packet):
    primary_effect: int | None
    secondary_effect: int | None

    @classmethod
    def read(cls, r: PacketReader) -> "SetBeaconEffect":
        primary = r.read_varint() if r.read_bool() else None
        secondary = r.read_varint() if r.read_bool() else None
        return cls(primary, secondary)


@register(State.PLAY, Direction.SERVERBOUND, "spectate_entity")
@dataclass(frozen=True, slots=True)
class SpectateEntity(Packet):
    entity_id: int

    @classmethod
    def read(cls, r: PacketReader) -> "SpectateEntity":
        return cls(r.read_varint())


@register(State.PLAY, Direction.SERVERBOUND, "spectate")
@dataclass(frozen=True, slots=True)
class SpectateTeleport(Packet):
    target: UUID

    @classmethod
    def read(cls, r: PacketReader) -> "SpectateTeleport":
        return cls(r.read_uuid())


# ===================================================================== PLAY (CLIENTBOUND)
@register(State.PLAY, Direction.CLIENTBOUND, "bundle_delimiter")
@dataclass(frozen=True, slots=True)
class BundleDelimiter(Packet):
    def write(self, w: PacketWriter) -> None:
        pass


@register(State.PLAY, Direction.CLIENTBOUND, "cookie_request")
@dataclass(frozen=True, slots=True)
class PlayCookieRequest(Packet):
    cookie: str

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.cookie)


@register(State.PLAY, Direction.CLIENTBOUND, "chat_suggestions")
@dataclass(frozen=True, slots=True)
class ChatSuggestions(Packet):
    ACTION_ADD = 0
    ACTION_REMOVE = 1
    ACTION_SET = 2

    action: int
    entries: tuple[str, ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.action).write_varint(len(self.entries))
        for entry in self.entries:
            w.write_string(entry)


@register(State.PLAY, Direction.CLIENTBOUND, "custom_payload")
@dataclass(frozen=True, slots=True)
class PlaySendPluginMessage(Packet):
    channel: str
    data: bytes

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.channel)
        w.write_bytes(self.data)


@dataclass(frozen=True, slots=True)
class TradeOffer:
    input1_id: int
    input1_count: int
    output: ItemStack
    input2_id: int | None = None
    input2_count: int = 0
    disabled: bool = False
    uses: int = 0
    max_uses: int = 12
    xp: int = 1
    special_price: int = 0
    price_multiplier: float = 0.05
    demand: int = 0


@register(State.PLAY, Direction.CLIENTBOUND, "trade_list")
@dataclass(frozen=True, slots=True)
class TradeList(Packet):
    window_id: int
    trades: tuple[TradeOffer, ...]
    villager_level: int = 1
    experience: int = 0
    is_regular_villager: bool = True
    can_restock: bool = True

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.window_id).write_varint(len(self.trades))
        for offer in self.trades:
            w.write_varint(offer.input1_id).write_varint(offer.input1_count).write_varint(0)
            write_slot(w, offer.output)
            w.write_bool(offer.input2_id is not None)
            if offer.input2_id is not None:
                w.write_varint(offer.input2_id).write_varint(offer.input2_count).write_varint(0)
            w.write_bool(offer.disabled)
            w.write_int(offer.uses)
            w.write_int(offer.max_uses)
            w.write_int(offer.xp)
            w.write_int(offer.special_price)
            w.write_float(offer.price_multiplier)
            w.write_int(offer.demand)
        w.write_varint(self.villager_level)
        w.write_varint(self.experience)
        w.write_bool(self.is_regular_villager)
        w.write_bool(self.can_restock)


@register(State.PLAY, Direction.CLIENTBOUND, "open_book")
@dataclass(frozen=True, slots=True)
class OpenBook(Packet):
    hand: int = 0

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.hand)


@register(State.PLAY, Direction.CLIENTBOUND, "ping")
@dataclass(frozen=True, slots=True)
class PlayPing(Packet):
    id: int

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.id)


@register(State.PLAY, Direction.CLIENTBOUND, "ping_response")
@dataclass(frozen=True, slots=True)
class PingResponse(Packet):
    LOG_LEVEL = TRACE
    id: int

    def write(self, w: PacketWriter) -> None:
        w.write_long(self.id)


@register(State.PLAY, Direction.CLIENTBOUND, "enter_combat_event")
@dataclass(frozen=True, slots=True)
class EnterCombatEvent(Packet):
    def write(self, w: PacketWriter) -> None:
        pass


@register(State.PLAY, Direction.CLIENTBOUND, "end_combat_event")
@dataclass(frozen=True, slots=True)
class EndCombatEvent(Packet):
    duration: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.duration)


@register(State.PLAY, Direction.CLIENTBOUND, "face_player")
@dataclass(frozen=True, slots=True)
class FacePlayer(Packet):
    feet_eyes: int
    x: float
    y: float
    z: float
    entity_id: int | None = None
    entity_feet_eyes: int = 0

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.feet_eyes)
        w.write_double(self.x).write_double(self.y).write_double(self.z)
        w.write_bool(self.entity_id is not None)
        if self.entity_id is not None:
            w.write_varint(self.entity_id).write_varint(self.entity_feet_eyes)


@register(State.PLAY, Direction.CLIENTBOUND, "player_rotation")
@dataclass(frozen=True, slots=True)
class PlayerRotation(Packet):
    yaw: float
    pitch: float
    relative_yaw: bool = False
    relative_pitch: bool = False

    def write(self, w: PacketWriter) -> None:
        w.write_float(self.yaw).write_bool(self.relative_yaw)
        w.write_float(self.pitch).write_bool(self.relative_pitch)


@register(State.PLAY, Direction.CLIENTBOUND, "recipe_book_remove")
@dataclass(frozen=True, slots=True)
class RecipeBookRemove(Packet):
    recipe_ids: tuple[int, ...]

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.recipe_ids))
        for recipe_id in self.recipe_ids:
            w.write_varint(recipe_id)


@register(State.PLAY, Direction.CLIENTBOUND, "remove_resource_pack")
@dataclass(frozen=True, slots=True)
class PlayRemoveResourcePack(Packet):
    uuid: UUID | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_bool(self.uuid is not None)
        if self.uuid is not None:
            w.write_uuid(self.uuid)


@register(State.PLAY, Direction.CLIENTBOUND, "add_resource_pack")
@dataclass(frozen=True, slots=True)
class PlayAddResourcePack(Packet):
    uuid: UUID
    url: str
    hash: str = ""
    forced: bool = False
    prompt: Node | str | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_uuid(self.uuid)
        w.write_string(self.url)
        w.write_string(self.hash)
        w.write_bool(self.forced)
        w.write_bool(self.prompt is not None)
        if self.prompt is not None:
            w.write_bytes(encode_network_nbt(coerce_text_node(self.prompt)))


@register(State.PLAY, Direction.CLIENTBOUND, "server_data")
@dataclass(frozen=True, slots=True)
class ServerData(Packet):
    motd: Node | str
    icon: bytes | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(coerce_text_node(self.motd)))
        w.write_bool(self.icon is not None)
        if self.icon is not None:
            w.write_byte_array(self.icon)


@register(State.PLAY, Direction.CLIENTBOUND, "camera")
@dataclass(frozen=True, slots=True)
class SetCamera(Packet):
    camera_id: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.camera_id)


@register(State.PLAY, Direction.CLIENTBOUND, "update_view_distance")
@dataclass(frozen=True, slots=True)
class UpdateViewDistance(Packet):
    view_distance: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.view_distance)


@register(State.PLAY, Direction.CLIENTBOUND, "set_cursor_item")
@dataclass(frozen=True, slots=True)
class SetCursorItem(Packet):
    item: ItemStack | None

    def write(self, w: PacketWriter) -> None:
        write_slot(w, self.item)


@register(State.PLAY, Direction.CLIENTBOUND, "attach_entity")
@dataclass(frozen=True, slots=True)
class AttachEntity(Packet):
    entity_id: int
    holding_entity_id: int

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.entity_id).write_int(self.holding_entity_id)


@register(State.PLAY, Direction.CLIENTBOUND, "set_passengers")
@dataclass(frozen=True, slots=True)
class SetPassengers(Packet):
    entity_id: int
    passengers: tuple[int, ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.entity_id).write_varint(len(self.passengers))
        for passenger_id in self.passengers:
            w.write_varint(passenger_id)


@register(State.PLAY, Direction.CLIENTBOUND, "teams")
@dataclass(frozen=True, slots=True)
class TeamsPacket(Packet):
    MODE_ADD = 0
    MODE_REMOVE = 1
    MODE_CHANGE = 2
    MODE_JOIN = 3
    MODE_LEAVE = 4

    team: str
    mode: int
    display_name: Node | str = ""
    flags: int = 3
    name_tag_visibility: int = 0
    collision_rule: int = 0
    formatting: int = 21
    prefix: Node | str = ""
    suffix: Node | str = ""
    players: tuple[str, ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.team).write_byte(self.mode)
        if self.mode in (self.MODE_ADD, self.MODE_CHANGE):
            w.write_bytes(encode_network_nbt(coerce_text_node(self.display_name)))
            w.write_ubyte(self.flags)
            w.write_varint(self.name_tag_visibility)
            w.write_varint(self.collision_rule)
            w.write_varint(self.formatting)
            w.write_bytes(encode_network_nbt(coerce_text_node(self.prefix)))
            w.write_bytes(encode_network_nbt(coerce_text_node(self.suffix)))
        if self.mode in (self.MODE_ADD, self.MODE_JOIN, self.MODE_LEAVE):
            w.write_varint(len(self.players))
            for entry in self.players:
                w.write_string(entry)


@register(State.PLAY, Direction.CLIENTBOUND, "simulation_distance")
@dataclass(frozen=True, slots=True)
class SimulationDistance(Packet):
    distance: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.distance)


@register(State.PLAY, Direction.CLIENTBOUND, "entity_sound_effect")
@dataclass(frozen=True, slots=True)
class EntitySoundEffect(Packet):
    sound: str
    category: int
    entity_id: int
    volume: float = 1.0
    pitch: float = 1.0
    seed: int = 0

    def write(self, w: PacketWriter) -> None:
        w.write_varint(0).write_string(self.sound).write_bool(False)
        w.write_varint(self.category).write_varint(self.entity_id)
        w.write_float(self.volume).write_float(self.pitch).write_long(self.seed)


@register(State.PLAY, Direction.CLIENTBOUND, "start_configuration")
@dataclass(frozen=True, slots=True)
class StartConfiguration(Packet):
    def write(self, w: PacketWriter) -> None:
        pass


@register(State.PLAY, Direction.CLIENTBOUND, "stop_sound")
@dataclass(frozen=True, slots=True)
class StopSound(Packet):
    source: int | None = None
    sound: str | None = None

    def write(self, w: PacketWriter) -> None:
        flags = (1 if self.source is not None else 0) | (2 if self.sound is not None else 0)
        w.write_byte(flags)
        if self.source is not None:
            w.write_varint(self.source)
        if self.sound is not None:
            w.write_string(self.sound)


@register(State.PLAY, Direction.CLIENTBOUND, "store_cookie")
@dataclass(frozen=True, slots=True)
class PlayStoreCookie(Packet):
    key: str
    value: bytes

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.key).write_byte_array(self.value)


@register(State.PLAY, Direction.CLIENTBOUND, "nbt_query_response")
@dataclass(frozen=True, slots=True)
class NbtQueryResponse(Packet):
    transaction_id: int
    tag: Node | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.transaction_id)
        if self.tag is not None:
            w.write_bytes(encode_network_nbt(self.tag))
        else:
            w.write_ubyte(0)


@register(State.PLAY, Direction.CLIENTBOUND, "entity_teleport")
@dataclass(frozen=True, slots=True)
class EntityTeleport(Packet):
    entity_id: int
    x: float
    y: float
    z: float
    yaw: float = 0.0
    pitch: float = 0.0
    on_ground: bool = False
    dx: float = 0.0
    dy: float = 0.0
    dz: float = 0.0
    flags: int = 0

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.entity_id)
        w.write_double(self.x).write_double(self.y).write_double(self.z)
        w.write_double(self.dx).write_double(self.dy).write_double(self.dz)
        w.write_float(self.yaw).write_float(self.pitch)
        w.write_uint(self.flags).write_bool(self.on_ground)


@register(State.PLAY, Direction.CLIENTBOUND, "set_ticking_state")
@dataclass(frozen=True, slots=True)
class SetTickingState(Packet):
    tick_rate: float = 20.0
    is_frozen: bool = False

    def write(self, w: PacketWriter) -> None:
        w.write_float(self.tick_rate).write_bool(self.is_frozen)


@register(State.PLAY, Direction.CLIENTBOUND, "step_tick")
@dataclass(frozen=True, slots=True)
class StepTick(Packet):
    tick_steps: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.tick_steps)


@register(State.PLAY, Direction.CLIENTBOUND, "transfer")
@dataclass(frozen=True, slots=True)
class PlayTransfer(Packet):
    host: str
    port: int = 25565

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.host).write_varint(self.port)


@register(State.PLAY, Direction.CLIENTBOUND, "tags")
@dataclass(frozen=True, slots=True)
class PlayUpdateTags(Packet):
    tags: dict[str, dict[str, list[int]]]

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.tags))
        for registry_id, tag_map in self.tags.items():
            w.write_string(registry_id)
            w.write_varint(len(tag_map))
            for tag_name, ids in tag_map.items():
                w.write_string(tag_name)
                w.write_varint(len(ids))
                for entry_id in ids:
                    w.write_varint(entry_id)


@register(State.PLAY, Direction.CLIENTBOUND, "custom_report_details")
@dataclass(frozen=True, slots=True)
class PlayCustomReportDetails(Packet):
    details: tuple[tuple[str, str], ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.details))
        for key, value in self.details:
            w.write_string(key).write_string(value)


@register(State.PLAY, Direction.CLIENTBOUND, "server_links")
@dataclass(frozen=True, slots=True)
class PlayServerLinks(Packet):
    links: tuple[tuple[int | Node | str, str], ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.links))
        for label, url in self.links:
            if isinstance(label, int):
                w.write_bool(True).write_varint(label).write_string(url)
            else:
                w.write_bool(False).write_bytes(encode_network_nbt(coerce_text_node(label))).write_string(url)


# ===================================================================== VEHICLES
@register(State.PLAY, Direction.SERVERBOUND, "vehicle_move")
@dataclass(frozen=True, slots=True)
class ServerboundVehicleMove(Packet):
    LOG_LEVEL = TRACE
    x: float
    y: float
    z: float
    yaw: float
    pitch: float
    on_ground: bool = False

    @classmethod
    def read(cls, r: PacketReader) -> "ServerboundVehicleMove":
        x = r.read_double()
        y = r.read_double()
        z = r.read_double()
        yaw = r.read_float()
        pitch = r.read_float()
        on_ground = r.read_bool() if r.remaining() else False
        return cls(x, y, z, yaw, pitch, on_ground)


@register(State.PLAY, Direction.CLIENTBOUND, "vehicle_move")
@dataclass(frozen=True, slots=True)
class ClientboundVehicleMove(Packet):
    LOG_LEVEL = TRACE
    x: float
    y: float
    z: float
    yaw: float
    pitch: float

    def write(self, w: PacketWriter) -> None:
        w.write_double(self.x).write_double(self.y).write_double(self.z).write_float(self.yaw).write_float(self.pitch)


@register(State.PLAY, Direction.SERVERBOUND, "steer_boat")
@dataclass(frozen=True, slots=True)
class SteerBoat(Packet):
    LOG_LEVEL = TRACE
    left_paddle: bool
    right_paddle: bool

    @classmethod
    def read(cls, r: PacketReader) -> "SteerBoat":
        return cls(r.read_bool(), r.read_bool())


@register(State.PLAY, Direction.CLIENTBOUND, "open_horse_window")
@dataclass(frozen=True, slots=True)
class OpenHorseWindow(Packet):
    window_id: int
    slot_count: int
    entity_id: int

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.window_id).write_varint(self.slot_count).write_int(self.entity_id)


@dataclass(frozen=True, slots=True)
class MapIcon:
    icon_type: int
    x: int
    z: int
    direction: int
    display_name: Node | str | None = None


@register(State.PLAY, Direction.CLIENTBOUND, "map")
@dataclass(frozen=True, slots=True)
class ClientboundMapItemData(Packet):
    map_id: int
    scale: int = 0
    locked: bool = False
    icons: tuple[MapIcon, ...] | None = None
    columns: int = 0
    rows: int = 0
    x: int = 0
    y: int = 0
    data: bytes = b""

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.map_id).write_byte(self.scale).write_bool(self.locked)
        w.write_bool(self.icons is not None)
        if self.icons is not None:
            w.write_varint(len(self.icons))
            for icon in self.icons:
                w.write_varint(icon.icon_type).write_byte(icon.x).write_byte(icon.z).write_ubyte(icon.direction & 255)
                w.write_bool(icon.display_name is not None)
                if icon.display_name is not None:
                    w.write_bytes(encode_network_nbt(coerce_text_node(icon.display_name)))
        w.write_ubyte(self.columns & 255)
        if self.columns > 0:
            w.write_ubyte(self.rows & 255).write_ubyte(self.x & 255).write_ubyte(self.y & 255)
            w.write_byte_array(self.data)
