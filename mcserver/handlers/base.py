"""Tüm durum işleyicilerinin (handler) ortak tabanı."""
from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

from ..protocol.packet import Packet

if TYPE_CHECKING:
    from ..connection import Connection


class Handler:
    """
    Bir bağlantı durumundaki paketleri işler. Alt sınıflar `self._table`'a
    {paket sınıfı: async metod} ekler. Tabloda olmayan paket sadece loglanır.
    """

    def __init__(self, conn: "Connection") -> None:
        self.conn = conn
        self._table: dict[type[Packet], Callable[[Packet], Awaitable[None]]] = {}

    async def handle(self, packet: Packet) -> None:
        fn = self._table.get(type(packet))
        if fn is None:
            self.conn.log.debug("%s için işleyici yok, yok sayıldı", type(packet).__name__)
            return
        await fn(packet)

    async def on_close(self) -> None:
        """Bağlantı kapanırken çağrılır (görevleri iptal etmek vb. için)."""
