"""Immutable text and the native update tag shared by both sign packet forms."""
from dataclasses import dataclass
import re

from ..protocol.nbt import Byte, Compound, String, encode_network_nbt


EMPTY_LINES = ('', '', '', '')
_FORMATTING = re.compile('§[0-9A-FK-OR]', re.IGNORECASE | re.ASCII)


@dataclass(frozen=True, slots=True)
class SignText:
    lines: tuple = EMPTY_LINES
    color: str = 'black'
    glowing: bool = False

    def _nbt(self):
        return Compound({
            'has_glowing_text': Byte(self.glowing),
            'color': String(self.color),
            'messages': {'type': 'list', 'value': {'type': 'string', 'value': self.lines}},
        })


_EMPTY_TEXT = SignText()


@dataclass(frozen=True, slots=True)
class Sign:
    front: SignText = _EMPTY_TEXT
    back: SignText = _EMPTY_TEXT
    waxed: bool = False

    def text(self, front):
        return self.front if front else self.back

    def with_text(self, front, text):
        return Sign(text, self.back, self.waxed) if front else Sign(self.front, text, self.waxed)

    def encode(self):
        return encode_network_nbt(Compound({
            'back_text': self.back._nbt(),
            'is_waxed': Byte(self.waxed),
            'front_text': self.front._nbt(),
        }))


EMPTY_SIGN = Sign()
EMPTY_SIGN_TAG = EMPTY_SIGN.encode()


def strip_sign_formatting(line):
    return _FORMATTING.sub('', line)
