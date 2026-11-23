"""
Paket taban sınıfı ve (durum, yön, id) -> sınıf kayıt defteri.

Her paket sınıfı `@register(State.X, Direction.Y, "paket_adı")` ile kaydedilir. ID, otomatik üretilen
`packet_ids.PACKET_NAMES` tablosundan isme göre bulunur; böylece ID'leri elle yazıp yanlışlıkla
karıştırmak mümkün değildir. Aynı (durum, yön) içinde aynı ID iki kez kaydedilirse import sırasında hata verir.
"""
from __future__ import annotations

import logging
from typing import Callable, ClassVar

from .buffer import PacketReader, PacketWriter
from .packet_ids import PACKET_NAMES
from .state import Direction, State


class Packet:
    __slots__ = ()
    STATE: ClassVar[State]
    DIRECTION: ClassVar[Direction]
    NAME: ClassVar[str]
    ID: ClassVar[int]
    #: Bu paket hangi log seviyesinde yazılsın? Çok sık gelenler TRACE'e alınır.
    LOG_LEVEL: ClassVar[int] = logging.DEBUG

    def cache_key(self):
        """Only immutable packets opt into the bounded shared frame cache."""
        return None

    def write(self, w: PacketWriter) -> None:  # sunucu -> istemci paketleri
        raise NotImplementedError(f"{type(self).__name__}.write yazılmadı")

    @classmethod
    def read(cls, r: PacketReader) -> "Packet":  # istemci -> sunucu paketleri
        raise NotImplementedError(f"{cls.__name__}.read yazılmadı")

    def describe(self, limit: int = 220) -> str:
        text = repr(self)
        return text if len(text) <= limit else text[: limit - 3] + "..."


_BY_ID: dict[tuple[State, Direction], dict[int, type[Packet]]] = {}
_NAME_TO_ID: dict[tuple[State, Direction], dict[str, int]] = {}

for _state in State:
    for _direction in Direction:
        names = PACKET_NAMES[_state.value][_direction.value]
        _BY_ID[(_state, _direction)] = {}
        _NAME_TO_ID[(_state, _direction)] = {name: pid for pid, name in names.items()}


def register(state: State, direction: Direction, name: str) -> Callable[[type[Packet]], type[Packet]]:
    def decorator(cls: type[Packet]) -> type[Packet]:
        try:
            pid = _NAME_TO_ID[(state, direction)][name]
        except KeyError:
            raise RuntimeError(
                f"{cls.__name__}: '{name}' adlı paket {state.value}/{direction.value} tablosunda yok "
                f"(packet_ids.py bu sürüme ait mi?)"
            ) from None
        table = _BY_ID[(state, direction)]
        if pid in table:
            raise RuntimeError(
                f"ID çakışması: {state.value}/{direction.value} 0x{pid:02X} hem "
                f"{table[pid].__name__} hem {cls.__name__} için kaydedildi"
            )
        cls.STATE, cls.DIRECTION, cls.NAME, cls.ID = state, direction, name, pid
        table[pid] = cls
        return cls

    return decorator


def lookup(state: State, direction: Direction, packet_id: int) -> type[Packet] | None:
    return _BY_ID[(state, direction)].get(packet_id)


def packet_name(state: State, direction: Direction, packet_id: int) -> str | None:
    """Uygulanmamış paketler için bile log'da gösterilecek isim."""
    return PACKET_NAMES[state.value][direction.value].get(packet_id)
