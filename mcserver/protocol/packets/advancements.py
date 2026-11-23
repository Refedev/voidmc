"""Java 26.1 advancement tree, progress and tab packets."""
from dataclasses import dataclass, field
import math
import re
from typing import ClassVar

from ...game_data import game_data
from ..buffer import PacketWriter, ProtocolError
from ..nbt import encode_network_nbt
from ..packet import Packet, register
from ..state import Direction, State
from .gameplay import ItemStack


MAX_ADVANCEMENTS = 512
MAX_CRITERIA = 64
MAX_ID = 256
MAX_CRITERION = 128
MAX_TREE_BYTES = 256 * 1024
_IDENTIFIER = re.compile(r'[a-z0-9_.-]+:[a-z0-9/._-]+')


def _valid_identifier(name):
    return isinstance(name, str) and len(name) <= MAX_ID and _IDENTIFIER.fullmatch(name) is not None


def _write_identifier(writer, name):
    if not _valid_identifier(name):
        raise ValueError('invalid advancement resource identifier')
    writer.write_string(name)


def _write_criterion(writer, name):
    if not isinstance(name, str) or not name or len(name.encode('utf-8')) > MAX_CRITERION:
        raise ValueError('invalid advancement criterion')
    writer.write_string(name)


@dataclass(frozen=True, slots=True)
class AdvancementDisplay:
    title: str | dict
    description: str | dict
    icon: ItemStack
    frame: int = 0  # TASK, CHALLENGE, GOAL
    background: str | None = None
    show_toast: bool = True
    hidden: bool = False
    x: float = 0.
    y: float = 0.

    def write(self, writer):
        if not isinstance(self.icon, ItemStack) or not game_data().valid_item(self.icon):
            raise ValueError('invalid advancement icon')
        if type(self.frame) is not int or not 0 <= self.frame <= 2:
            raise ValueError('invalid advancement frame')
        if type(self.show_toast) is not bool or type(self.hidden) is not bool:
            raise ValueError('advancement display flags must be boolean')
        if not all(type(value) in (int, float) and abs(value) <= 32768 and math.isfinite(value)
                   for value in (self.x, self.y)):
            raise ValueError('invalid advancement display location')
        for text in (self.title, self.description):
            component = {'type': 'string', 'value': text} if isinstance(text, str) else text
            encoded = encode_network_nbt(component)
            if len(encoded) > 4096:
                raise ValueError('advancement text component exceeds 4096 bytes')
            writer.write_bytes(encoded)
        icon = self.icon
        # ItemStackTemplate places the item ID ahead of the stack count.
        writer.write_varint(icon.item_id).write_varint(icon.count).write_varint(len(icon.components)).write_varint(0)
        for component, payload in icon.components:
            writer.write_varint(component).write_bytes(payload)
        flags = (self.background is not None) | (self.show_toast << 1) | (self.hidden << 2)
        writer.write_varint(self.frame).write_int(flags)
        if self.background is not None:
            _write_identifier(writer, self.background)
        writer.write_float(self.x).write_float(self.y)


@dataclass(frozen=True, slots=True)
class Advancement:
    id: str
    requirements: tuple[tuple[str, ...], ...]
    parent: str | None = None
    display: AdvancementDisplay | None = None
    telemetry: bool = False
    criteria: tuple[str, ...] = field(init=False, repr=False)
    payload: bytes = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if type(self.requirements) is not tuple or len(self.requirements) > MAX_CRITERIA:
            raise ValueError('invalid advancement requirement groups')
        if type(self.telemetry) is not bool:
            raise ValueError('advancement telemetry flag must be boolean')
        writer = PacketWriter()
        _write_identifier(writer, self.id)
        writer.write_bool(self.parent is not None)
        if self.parent is not None:
            _write_identifier(writer, self.parent)
        writer.write_bool(self.display is not None)
        if self.display is not None:
            if not isinstance(self.display, AdvancementDisplay):
                raise ValueError('invalid advancement display')
            self.display.write(writer)
        writer.write_varint(len(self.requirements))
        names = {}
        count = 0
        for group in self.requirements:
            if type(group) is not tuple or not group or count + len(group) > MAX_CRITERIA:
                raise ValueError('invalid advancement requirements')
            count += len(group)
            writer.write_varint(len(group))
            for name in group:
                _write_criterion(writer, name)
                names[name] = None
        object.__setattr__(self, 'criteria', tuple(names))
        object.__setattr__(self, 'payload', writer.write_bool(self.telemetry).getvalue())


@register(State.PLAY, Direction.SERVERBOUND, 'advancement_tab')
@dataclass(frozen=True, slots=True)
class SeenAdvancements(Packet):
    OPENED: ClassVar[int] = 0
    CLOSED: ClassVar[int] = 1
    action: int
    tab: str | None = None

    @classmethod
    def read(cls, reader):
        action = reader.read_varint()
        if action == cls.OPENED:
            tab = reader.read_string(MAX_ID)
            if not _valid_identifier(tab):
                raise ProtocolError('invalid advancement tab identifier')
            return cls(action, tab)
        if action == cls.CLOSED:
            return cls(action)
        raise ProtocolError('invalid advancement screen action')


@register(State.PLAY, Direction.CLIENTBOUND, 'select_advancement_tab')
@dataclass(frozen=True, slots=True)
class SelectAdvancementTab(Packet):
    tab: str | None

    def write(self, writer):
        writer.write_bool(self.tab is not None)
        if self.tab is not None:
            _write_identifier(writer, self.tab)


@register(State.PLAY, Direction.CLIENTBOUND, 'advancements')
@dataclass(frozen=True, slots=True)
class UpdateAdvancements(Packet):
    reset: bool = False
    added: tuple[Advancement, ...] = ()
    removed: tuple[str, ...] = ()
    progress: tuple[tuple[str, tuple[tuple[str, int | None], ...]], ...] = ()
    show_toasts: bool = True

    def write(self, writer):
        if max(len(self.added), len(self.removed), len(self.progress)) > MAX_ADVANCEMENTS:
            raise ValueError('too many advancements in a packet')
        if sum(len(entry.payload) for entry in self.added) > MAX_TREE_BYTES:
            raise ValueError('advancement definitions exceed the packet budget')
        writer.write_bool(self.reset).write_varint(len(self.added))
        for entry in self.added:
            writer.write_bytes(entry.payload)
        writer.write_varint(len(self.removed))
        for identifier in self.removed:
            _write_identifier(writer, identifier)
        writer.write_varint(len(self.progress))
        for identifier, criteria in self.progress:
            _write_identifier(writer, identifier)
            if len(criteria) > MAX_CRITERIA:
                raise ValueError('too many criteria in an advancement')
            writer.write_varint(len(criteria))
            for name, instant in criteria:
                _write_criterion(writer, name)
                writer.write_bool(instant is not None)
                if instant is not None:
                    if type(instant) is not int or not -(1 << 63) <= instant < (1 << 63):
                        raise ValueError('invalid advancement timestamp')
                    writer.write_long(instant)
        writer.write_bool(self.show_toasts)
