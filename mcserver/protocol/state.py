"""
Bağlantı durumları (phase) ve paket yönü.

Aynı paket numarası farklı durumlarda farklı anlama gelir (örn. 0x00: Handshake / Status Request /
Login Start / Client Information ...). Bu yüzden paketler HER ZAMAN (state, direction, id) üçlüsüyle
tanımlanır; sadece id ile asla.
"""
from __future__ import annotations

from enum import Enum


class State(Enum):
    HANDSHAKE = "handshake"
    STATUS = "status"
    LOGIN = "login"
    CONFIGURATION = "configuration"
    PLAY = "play"


class Direction(Enum):
    SERVERBOUND = "serverbound"  # istemci -> sunucu  (C2S)
    CLIENTBOUND = "clientbound"  # sunucu -> istemci  (S2C)

    @property
    def arrow(self) -> str:
        return "C->S" if self is Direction.SERVERBOUND else "S->C"
