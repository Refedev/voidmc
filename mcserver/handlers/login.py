"""LOGIN durumu işleyicisi (çevrimdışı mod)."""
from __future__ import annotations

import hashlib
import hmac
import re
import uuid as uuid_lib

from ..protocol.buffer import PacketReader
from ..protocol.packet_ids import MINECRAFT_VERSION, PROTOCOL_VERSION
from ..protocol.packets.login import (
    LoginAcknowledged,
    LoginPluginRequest,
    LoginPluginResponse,
    LoginStart,
    LoginSuccess,
    ProfileProperty,
    SetCompression,
)
from ..protocol.state import State
from .base import Handler

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,16}$")
_VELOCITY_CHANNEL = "velocity:player_info"
_VELOCITY_MAX_VERSION = 4
_VELOCITY_MAX_PROPERTIES = 32


def offline_uuid(username: str) -> uuid_lib.UUID:
    """Vanilla'nın çevrimdışı oyuncu UUID'si: UUID v3 (MD5) over 'OfflinePlayer:<isim>'."""
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{username}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return uuid_lib.UUID(bytes=bytes(digest))


class LoginHandler(Handler):
    def __init__(self, conn) -> None:
        super().__init__(conn)
        self._velocity_message_id: int | None = None
        self._table = {
            LoginStart: self.on_login_start,
            LoginPluginResponse: self.on_login_plugin_response,
            LoginAcknowledged: self.on_login_acknowledged,
        }

    async def _finish_login(
        self,
        username: str,
        player_uuid: uuid_lib.UUID,
        properties: list[ProfileProperty],
    ) -> None:
        c = self.conn
        # Reserve identity until every leave hook has finished. Reusing the same
        # offline UUID sooner can remove a newly joined profile during old cleanup.
        if any(other is not c and other.username == username
               for other in c.server.connections.values()):
            await c.disconnect("Bu oyuncu zaten bağlı")
            return

        c.username = username
        c.uuid = player_uuid
        c.profile_properties = tuple(properties)
        c.log.info(
            "Giriş isteği: kullanıcı=%s, uuid=%s, özellik=%d",
            username,
            c.uuid,
            len(c.profile_properties),
        )

        threshold = c.cfg.compression_threshold
        if threshold >= 0:
            await c.send(SetCompression(threshold))
            c.compression_threshold = threshold  # bu andan itibaren iki yönde de sıkıştırma başlığı var
            c.log.debug("Sıkıştırma açıldı (eşik=%d bayt)", threshold)

        await c.send(LoginSuccess(c.uuid, c.username, properties))
        # Sıradaki adım: istemci LoginAcknowledged gönderecek.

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

        if c.cfg.proxy_mode == "velocity":
            self._velocity_message_id = 1
            await c.send(LoginPluginRequest(1, _VELOCITY_CHANNEL, b"\x01"))
            return

        await self._finish_login(p.username, offline_uuid(p.username), [])

    async def on_login_plugin_response(self, p: LoginPluginResponse) -> None:
        c = self.conn
        expected_id = self._velocity_message_id
        self._velocity_message_id = None
        if expected_id is None or p.message_id != expected_id:
            await c.disconnect("Unexpected login plugin response")
            return
        if p.data is None or len(p.data) < 33:
            await c.disconnect("Velocity forwarding required")
            return

        signature, payload = p.data[:32], p.data[32:]
        secret = (c.cfg.velocity_secret or "").encode("utf-8")
        expected_sig = hmac.new(secret, payload, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected_sig):
            await c.disconnect("Invalid Velocity forwarding signature")
            return

        r = PacketReader(payload)
        version = r.read_varint()
        if not 1 <= version <= _VELOCITY_MAX_VERSION:
            await c.disconnect("Unsupported Velocity forwarding version")
            return
        forwarded_address = r.read_string(256)
        forwarded_uuid = r.read_uuid()
        forwarded_username = r.read_string(16)
        prop_count = r.read_varint()
        if not 0 <= prop_count <= _VELOCITY_MAX_PROPERTIES:
            await c.disconnect("Invalid Velocity profile properties")
            return
        properties: list[ProfileProperty] = []
        for _ in range(prop_count):
            name = r.read_string(32767)
            value = r.read_string(32767)
            sig = r.read_string(32767) if r.read_bool() else None
            properties.append(ProfileProperty(name, value, sig))

        if not _USERNAME_RE.match(forwarded_username):
            await c.disconnect("Geçersiz kullanıcı adı")
            return
        c.peer = forwarded_address
        await self._finish_login(forwarded_username, forwarded_uuid, properties)

    async def on_login_acknowledged(self, p: LoginAcknowledged) -> None:
        c = self.conn
        c.log.info("Giriş tamam (%s), CONFIGURATION aşamasına geçiliyor", c.username)
        c.set_state(State.CONFIGURATION)
        await c.configuration.begin()
