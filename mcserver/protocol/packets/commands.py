"""26.1 Brigadier command tree and tab-completion codecs."""
from __future__ import annotations

from dataclasses import dataclass

from ..buffer import PacketReader, PacketWriter, encode_varint
from ..nbt import Node, encode_network_nbt
from ..packet import Packet, register
from ..state import Direction, State

NODE_ROOT = 0
NODE_LITERAL = 1
NODE_ARGUMENT = 2

FLAG_EXECUTABLE = 0x04
FLAG_REDIRECT = 0x08
FLAG_SUGGESTIONS = 0x10

PARSER_BOOL = 0
PARSER_FLOAT = 1
PARSER_DOUBLE = 2
PARSER_INTEGER = 3
PARSER_LONG = 4
PARSER_STRING = 5
PARSER_ENTITY = 6
PARSER_BLOCK_POS = 8
PARSER_VEC3 = 10
PARSER_BLOCK_STATE = 12
PARSER_ITEM_STACK = 14
PARSER_GAMEMODE = 42
PARSER_RESOURCE = 46

STRING_SINGLE_WORD = 0
STRING_QUOTABLE_PHRASE = 1
STRING_GREEDY_PHRASE = 2


def entity_properties(*, single: bool = False, players_only: bool = False) -> bytes:
    flags = (1 if single else 0) | (2 if players_only else 0)
    return bytes((flags,))


def resource_properties(registry: str) -> bytes:
    return PacketWriter().write_string(registry).getvalue()


def string_properties(behavior: int = STRING_SINGLE_WORD) -> bytes:
    if behavior not in (STRING_SINGLE_WORD, STRING_QUOTABLE_PHRASE, STRING_GREEDY_PHRASE):
        raise ValueError("invalid brigadier:string behavior")
    return encode_varint(behavior)


def number_properties(kind: int, min_val=None, max_val=None) -> bytes:
    flags = (1 if min_val is not None else 0) | (2 if max_val is not None else 0)
    w = PacketWriter().write_ubyte(flags)
    if kind == PARSER_FLOAT:
        if min_val is not None:
            w.write_float(float(min_val))
        if max_val is not None:
            w.write_float(float(max_val))
    elif kind == PARSER_DOUBLE:
        if min_val is not None:
            w.write_double(float(min_val))
        if max_val is not None:
            w.write_double(float(max_val))
    elif kind == PARSER_INTEGER:
        if min_val is not None:
            w.write_int(int(min_val))
        if max_val is not None:
            w.write_int(int(max_val))
    elif kind == PARSER_LONG:
        if min_val is not None:
            w.write_long(int(min_val))
        if max_val is not None:
            w.write_long(int(max_val))
    else:
        raise ValueError("number_properties requires a numeric parser ID")
    return w.getvalue()


@dataclass(frozen=True, slots=True)
class CommandNode:
    kind: int
    children: tuple[int, ...] = ()
    executable: bool = False
    redirect: int | None = None
    name: str | None = None
    parser_id: int | None = None
    properties: bytes = b""
    suggestions_type: str | None = None

    def write(self, w: PacketWriter) -> None:
        flags = (
            (self.kind & 0x03)
            | (FLAG_EXECUTABLE if self.executable else 0)
            | (FLAG_REDIRECT if self.redirect is not None else 0)
            | (FLAG_SUGGESTIONS if (self.kind == NODE_ARGUMENT and self.suggestions_type is not None) else 0)
        )
        w.write_ubyte(flags)
        w.write_varint(len(self.children))
        for idx in self.children:
            w.write_varint(idx)
        if self.redirect is not None:
            w.write_varint(self.redirect)
        if self.kind == NODE_LITERAL:
            w.write_string(self.name or "")
        elif self.kind == NODE_ARGUMENT:
            w.write_string(self.name or "")
            w.write_varint(0 if self.parser_id is None else self.parser_id)
            if self.properties:
                w.write_bytes(self.properties)
            if self.suggestions_type is not None:
                w.write_string(self.suggestions_type)


@register(State.PLAY, Direction.CLIENTBOUND, "declare_commands")
@dataclass(frozen=True, slots=True)
class DeclareCommands(Packet):
    nodes: tuple[CommandNode, ...]
    root_index: int = 0

    def write(self, w: PacketWriter) -> None:
        w.write_varint(len(self.nodes))
        for node in self.nodes:
            node.write(w)
        w.write_varint(self.root_index)


@register(State.PLAY, Direction.SERVERBOUND, "tab_complete")
@dataclass(frozen=True, slots=True)
class TabCompleteRequest(Packet):
    transaction_id: int
    text: str

    @classmethod
    def read(cls, r: PacketReader) -> "TabCompleteRequest":
        return cls(r.read_varint(), r.read_string(32500))


@register(State.PLAY, Direction.CLIENTBOUND, "tab_complete")
@dataclass(frozen=True, slots=True)
class TabCompleteResponse(Packet):
    transaction_id: int
    start: int
    length: int
    matches: tuple[tuple[str, Node | None], ...] = ()

    def write(self, w: PacketWriter) -> None:
        w.write_varint(self.transaction_id)
        w.write_varint(self.start)
        w.write_varint(self.length)
        w.write_varint(len(self.matches))
        for text, tooltip in self.matches:
            w.write_string(text)
            w.write_bool(tooltip is not None)
            if tooltip is not None:
                w.write_bytes(encode_network_nbt(tooltip))
