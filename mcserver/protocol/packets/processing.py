"""Exact 26.1 window data, independent of item content state IDs."""
from dataclasses import dataclass
from ..packet import Packet,register
from ..state import State,Direction


@register(State.PLAY,Direction.CLIENTBOUND,'craft_progress_bar')
@dataclass(slots=True)
class WindowProperty(Packet):
    window:int
    property:int
    value:int
    def write(self,w):w.write_varint(self.window).write_short(self.property).write_short(self.value)
