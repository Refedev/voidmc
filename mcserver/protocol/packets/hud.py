"""26.1 HUD & display packets: BossBar, Titles, ActionBar, Tab List, and Scoreboard."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from ..buffer import PacketWriter
from ..nbt import Node, encode_network_nbt, text_component
from ..packet import Packet, register
from ..state import Direction, State


def coerce_text_node(value: Node | str | None, *, color: str | None = None) -> Node:
    if isinstance(value, dict):
        return value
    return text_component("" if value is None else str(value), color=color)


@register(State.PLAY, Direction.CLIENTBOUND, "boss_bar")
@dataclass(frozen=True, slots=True)
class BossBar(Packet):
    ACTION_ADD = 0
    ACTION_REMOVE = 1
    ACTION_UPDATE_HEALTH = 2
    ACTION_UPDATE_TITLE = 3
    ACTION_UPDATE_STYLE = 4
    ACTION_UPDATE_FLAGS = 5

    COLOR_PINK = 0
    COLOR_BLUE = 1
    COLOR_RED = 2
    COLOR_GREEN = 3
    COLOR_YELLOW = 4
    COLOR_PURPLE = 5
    COLOR_WHITE = 6

    DIV_NONE = 0
    DIV_6 = 1
    DIV_10 = 2
    DIV_12 = 3
    DIV_20 = 4

    FLAG_DARKEN_SKY = 0x01
    FLAG_DRAGON_BAR = 0x02
    FLAG_CREATE_FOG = 0x04

    uuid: UUID
    action: int
    title: Node | None = None
    health: float = 1.0
    color: int = 0
    dividers: int = 0
    flags: int = 0

    def write(self, w: PacketWriter) -> None:
        w.write_uuid(self.uuid).write_varint(self.action)
        if self.action == self.ACTION_ADD:
            w.write_bytes(encode_network_nbt(coerce_text_node(self.title)))
            w.write_float(self.health)
            w.write_varint(self.color)
            w.write_varint(self.dividers)
            w.write_ubyte(self.flags)
        elif self.action == self.ACTION_UPDATE_HEALTH:
            w.write_float(self.health)
        elif self.action == self.ACTION_UPDATE_TITLE:
            w.write_bytes(encode_network_nbt(coerce_text_node(self.title)))
        elif self.action == self.ACTION_UPDATE_STYLE:
            w.write_varint(self.color).write_varint(self.dividers)
        elif self.action == self.ACTION_UPDATE_FLAGS:
            w.write_ubyte(self.flags)
        elif self.action != self.ACTION_REMOVE:
            raise ValueError(f"invalid boss_bar action: {self.action}")


@register(State.PLAY, Direction.CLIENTBOUND, "set_title_text")
@dataclass(frozen=True, slots=True)
class SetTitleText(Packet):
    text: Node

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(coerce_text_node(self.text)))


@register(State.PLAY, Direction.CLIENTBOUND, "set_title_subtitle")
@dataclass(frozen=True, slots=True)
class SetTitleSubtitle(Packet):
    text: Node

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(coerce_text_node(self.text)))


@register(State.PLAY, Direction.CLIENTBOUND, "set_title_time")
@dataclass(frozen=True, slots=True)
class SetTitleTime(Packet):
    fade_in: int = 10
    stay: int = 70
    fade_out: int = 20

    def write(self, w: PacketWriter) -> None:
        w.write_int(self.fade_in).write_int(self.stay).write_int(self.fade_out)


@register(State.PLAY, Direction.CLIENTBOUND, "clear_titles")
@dataclass(frozen=True, slots=True)
class ClearTitles(Packet):
    reset: bool = True

    def write(self, w: PacketWriter) -> None:
        w.write_bool(self.reset)


@register(State.PLAY, Direction.CLIENTBOUND, "playerlist_header")
@dataclass(frozen=True, slots=True)
class PlayerListHeader(Packet):
    header: Node
    footer: Node

    def write(self, w: PacketWriter) -> None:
        w.write_bytes(encode_network_nbt(coerce_text_node(self.header)))
        w.write_bytes(encode_network_nbt(coerce_text_node(self.footer)))


@register(State.PLAY, Direction.CLIENTBOUND, "scoreboard_display_objective")
@dataclass(frozen=True, slots=True)
class ScoreboardDisplayObjective(Packet):
    SLOT_LIST = 0
    SLOT_SIDEBAR = 1
    SLOT_BELOW_NAME = 2

    position: int
    name: str

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.position).write_string(self.name)


@register(State.PLAY, Direction.CLIENTBOUND, "scoreboard_objective")
@dataclass(frozen=True, slots=True)
class ScoreboardObjective(Packet):
    ACTION_CREATE = 0
    ACTION_REMOVE = 1
    ACTION_UPDATE = 2

    TYPE_INTEGER = 0
    TYPE_HEARTS = 1

    FORMAT_BLANK = 0
    FORMAT_STYLED = 1
    FORMAT_FIXED = 2

    name: str
    action: int
    display_text: Node | None = None
    render_type: int = TYPE_INTEGER
    number_format: int | None = None
    styling: Node | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.name).write_byte(self.action)
        if self.action in (self.ACTION_CREATE, self.ACTION_UPDATE):
            w.write_bytes(encode_network_nbt(coerce_text_node(self.display_text)))
            w.write_varint(self.render_type)
            w.write_bool(self.number_format is not None)
            if self.number_format is not None:
                w.write_varint(self.number_format)
                if self.number_format in (self.FORMAT_STYLED, self.FORMAT_FIXED):
                    w.write_bytes(encode_network_nbt(coerce_text_node(self.styling)))
        elif self.action != self.ACTION_REMOVE:
            raise ValueError(f"invalid scoreboard_objective action: {self.action}")


@register(State.PLAY, Direction.CLIENTBOUND, "scoreboard_score")
@dataclass(frozen=True, slots=True)
class ScoreboardScore(Packet):
    entity_name: str
    objective_name: str
    value: int
    display_name: Node | None = None
    number_format: int | None = None
    styling: Node | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.entity_name)
        w.write_string(self.objective_name)
        w.write_varint(self.value)
        w.write_bool(self.display_name is not None)
        if self.display_name is not None:
            w.write_bytes(encode_network_nbt(coerce_text_node(self.display_name)))
        w.write_bool(self.number_format is not None)
        if self.number_format is not None:
            w.write_varint(self.number_format)
            if self.number_format in (ScoreboardObjective.FORMAT_STYLED, ScoreboardObjective.FORMAT_FIXED):
                w.write_bytes(encode_network_nbt(coerce_text_node(self.styling)))


@register(State.PLAY, Direction.CLIENTBOUND, "reset_score")
@dataclass(frozen=True, slots=True)
class ResetScore(Packet):
    entity_name: str
    objective_name: str | None = None

    def write(self, w: PacketWriter) -> None:
        w.write_string(self.entity_name)
        w.write_bool(self.objective_name is not None)
        if self.objective_name is not None:
            w.write_string(self.objective_name)


@register(State.PLAY, Direction.CLIENTBOUND, "tracked_waypoint")
@dataclass(frozen=True, slots=True)
class TrackedWaypoint(Packet):
    """26.1 player UUID variant. Coordinates are signed VarInts, not packed positions."""
    TRACK = 0
    UNTRACK = 1
    UPDATE = 2

    operation: int
    target: UUID
    position: tuple[int, int, int] | tuple[int, int] | float | None = None
    style: str = "minecraft:default"
    color: int | None = None

    def write(self, w: PacketWriter):
        if self.operation not in (self.TRACK, self.UNTRACK, self.UPDATE):
            raise ValueError("invalid waypoint operation")
        pos = self.position
        if (pos is None) != (self.operation == self.UNTRACK):
            raise ValueError("only waypoint removal has an empty position")
        w.write_varint(self.operation).write_bool(True).write_uuid(self.target)
        w.write_string(self.style).write_bool(self.color is not None)
        if self.color is not None:
            w.write_bytes(self.color.to_bytes(3, 'big'))
        if pos is None:
            w.write_varint(0)
        elif isinstance(pos, float):
            w.write_varint(3).write_float(pos)
        elif len(pos) in (2, 3):
            w.write_varint(1 if len(pos) == 3 else 2)
            for value in pos:
                w.write_varint(value)
        else:
            raise ValueError("expected block, chunk or azimuth")
