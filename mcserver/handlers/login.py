"""LOGIN durumu işleyicisi (çevrimdışı mod)."""
from __future__ import annotations

import hashlib
import re
import uuid as uuid_lib

from ..protocol.packet_ids import MINECRAFT_VERSION, PROTOCOL_VERSION
from ..protocol.packets.login import LoginAcknowledged, LoginStart, LoginSuccess, SetCompression
from ..protocol.state import State
from .base import Handler

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,16}$")


def offline_uuid(username: str) -> uuid_lib.UUID:
    """Vanilla'nın çevrimdışı oyuncu UUID'si: UUID v3 (MD5) over 'OfflinePlayer:<isim>'."""
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{username}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return uuid_lib.UUID(bytes=bytes(digest))


class LoginHandler(Handler):
    def __init__(self, conn) -> None:
        super().__init__(conn)
        self._table = {LoginStart: self.on_login_start, LoginAcknowledged: self.on_login_acknowledged}

    async def on_login_start(self, p: LoginStart) -> None:
        c = self.conn

        if c.protocol_version != PROTOCOL_VERSION:
            await c.disconnect(
                f"Desteklenmeyen istemci sürümü / Unsupported client version. "
                f"Bu sunucu Minecraft {MINECRAFT_VERSION} (protokol {PROTOCOL_VERSION}) gerektirir; "
                f"senin protokolün: {c.protocol_version}."
            )
            return
        if not _USERNAME_RE.match(p.username):
            await c.disconnect("Geçersiz kullanıcı adı")
            return
        if c.server.authenticated_players() >= c.cfg.max_players:
            await c.disconnect("Sunucu dolu")
            return
        # Reserve identity until every leave hook has finished. Reusing the same
        # offline UUID sooner can remove a newly joined profile during old cleanup.
        if any(other is not c and other.username == p.username
               for other in c.server.connections.values()):
            await c.disconnect("Bu oyuncu zaten bağlı")
            return

        c.username = p.username
        c.uuid = offline_uuid(p.username)
        c.log.info("Giriş isteği: kullanıcı=%s, istemcinin gönderdiği uuid=%s, çevrimdışı uuid=%s", p.username, p.uuid, c.uuid)

        threshold = c.cfg.compression_threshold
        if threshold >= 0:
            await c.send(SetCompression(threshold))
            c.compression_threshold = threshold  # bu andan itibaren iki yönde de sıkıştırma başlığı var
            c.log.debug("Sıkıştırma açıldı (eşik=%d bayt)", threshold)

        await c.send(LoginSuccess(c.uuid, c.username, []))
        # Sıradaki adım: istemci LoginAcknowledged gönderecek.

    async def on_login_acknowledged(self, p: LoginAcknowledged) -> None:
        c = self.conn
        c.log.info("Giriş tamam (%s), CONFIGURATION aşamasına geçiliyor", c.username)
        c.set_state(State.CONFIGURATION)
        await c.configuration.begin()
