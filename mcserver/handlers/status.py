"""STATUS durumu işleyicisi: sunucu listesi bilgisi ve ping."""
from __future__ import annotations

import json

from ..protocol.packet_ids import MINECRAFT_VERSION, PROTOCOL_VERSION
from ..protocol.packets.status import PingRequest, PongResponse, StatusRequest, StatusResponse
from .base import Handler


class StatusHandler(Handler):
    def __init__(self, conn) -> None:
        super().__init__(conn)
        self._table = {StatusRequest: self.on_status_request, PingRequest: self.on_ping}

    async def on_status_request(self, p: StatusRequest) -> None:
        cfg = self.conn.cfg
        info = {
            "version": {"name": MINECRAFT_VERSION, "protocol": PROTOCOL_VERSION},
            "players": {"max": cfg.max_players, "online": self.conn.server.online_players(), "sample": []},
            "description": {"text": cfg.motd},
            "enforcesSecureChat": False,
        }
        await self.conn.send(StatusResponse(json.dumps(info, ensure_ascii=False)))

    async def on_ping(self, p: PingRequest) -> None:
        await self.conn.send(PongResponse(p.payload))
        await self.conn.close()  # vanilla de ping'den sonra bağlantıyı kapatır
