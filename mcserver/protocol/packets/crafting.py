"""26.1 recipe-book wire codecs; recipe displays are prevalidated encoded data."""
from dataclasses import dataclass
from ..packet import Packet,register
from ..state import State,Direction
from .gameplay import limited_count


@register(State.PLAY,Direction.SERVERBOUND,'craft_recipe_request')
@dataclass(slots=True)
class CraftRecipeRequest(Packet):
    window:int
    recipe:int
    make_all:bool
    @classmethod
    def read(cls,r):return cls(r.read_varint(),r.read_varint(),r.read_bool())


@register(State.PLAY,Direction.SERVERBOUND,'recipe_book')
@dataclass(slots=True)
class RecipeBookState(Packet):
    book:int
    open:bool
    filtering:bool
    @classmethod
    def read(cls,r):return cls(r.read_varint(),r.read_bool(),r.read_bool())


@register(State.PLAY,Direction.SERVERBOUND,'displayed_recipe')
@dataclass(slots=True)
class RecipeSeen(Packet):
    recipe:int
    @classmethod
    def read(cls,r):return cls(r.read_varint())


@register(State.PLAY,Direction.CLIENTBOUND,'recipe_book_settings')
@dataclass(slots=True)
class RecipeBookSettings(Packet):
    flags:int=0
    def write(self,w):
        for bit in range(8):w.write_bool(bool(self.flags&(1<<bit)))


@register(State.PLAY,Direction.CLIENTBOUND,'recipe_book_add')
@dataclass(slots=True)
class RecipeBookAdd(Packet):
    body:bytes
    def write(self,w):w.write_bytes(self.body)


@register(State.PLAY,Direction.CLIENTBOUND,'craft_recipe_response')
@dataclass(slots=True)
class CraftRecipeGhost(Packet):
    window:int
    display:bytes
    def write(self,w):w.write_varint(self.window).write_bytes(self.display)


@register(State.PLAY,Direction.CLIENTBOUND,'declare_recipes')
@dataclass(slots=True)
class RecipeProperties(Packet):
    # Prevalidated selected-service input sets and stonecutter displays.
    body:bytes=b'\x00\x00'
    def write(self,w):w.write_bytes(self.body)
