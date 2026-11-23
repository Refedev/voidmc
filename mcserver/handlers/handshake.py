"""HANDSHAKE durumu işleyicisi: niyete göre STATUS veya LOGIN durumuna geçirir."""
from __future__ import annotations

from ..protocol.packets.handshake import INTENT_LOGIN, INTENT_STATUS, INTENT_TRANSFER, Handshake
from ..protocol.state import State
from .base import Handler


class HandshakeHandler(Handler):
    def __init__(self, conn) -> None:
        super().__init__(conn)
        self._table = {Handshake: self.on_handshake}

    async def on_handshake(self, p: Handshake) -> None:
        c = self.conn
        c.protocol_version = p.protocol_version
        c.server_address = p.server_address
        intent_names = {INTENT_STATUS: "STATUS", INTENT_LOGIN: "LOGIN", INTENT_TRANSFER: "TRANSFER"}
        c.log.info(
            "Handshake: istemci protokolü=%d, bağlandığı adres=%s:%d, niyet=%s",
            p.protocol_version, p.server_address, p.server_port, intent_names.get(p.intent, p.intent),
        )
        if p.intent == INTENT_STATUS:
            c.set_state(State.STATUS)
        elif p.intent in (INTENT_LOGIN, INTENT_TRANSFER):
            c.set_state(State.LOGIN)
        else:
            c.log.warning("Geçersiz handshake niyeti: %d", p.intent)
            await c.close()
