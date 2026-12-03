"""CONFIGURATION durumu işleyicisi: registry'leri ve etiketleri gönderir, sonra PLAY'e geçer."""
from __future__ import annotations

from ..events import CookieResponseEvent, ResourcePackStatusEvent
from ..protocol.buffer import PacketReader, PacketWriter
from ..protocol.packets.configuration import (
    ConfigClientInformation,
    ConfigFinish,
    ConfigFinishAck,
    ConfigKeepAliveResponse,
    ConfigPluginMessage,
    ConfigPong,
    ConfigSendPluginMessage,
    FeatureFlags,
)
from ..protocol.packets.protocol_extra import (
    AcceptCodeOfConduct,
    ClientKnownPacks,
    ConfigCookieResponse,
    ConfigResourcePackStatus,
)
from ..protocol.state import State
from .base import Handler

class ConfigurationHandler(Handler):
    def __init__(self, conn) -> None:
        super().__init__(conn)
        self._table = {
            ConfigClientInformation: self.on_client_information,
            ConfigPluginMessage: self.on_plugin_message,
            ConfigFinishAck: self.on_finish_ack,
            ConfigKeepAliveResponse: self.on_ignored,
            ConfigPong: self.on_ignored,
            ClientKnownPacks: self.on_known_packs,
            ConfigCookieResponse: self.on_cookie_response,
            ConfigResourcePackStatus: self.on_resource_pack_status,
            AcceptCodeOfConduct: self.on_ignored,
        }

    async def begin(self) -> None:
        """LOGIN biter bitmez sunucunun yapması gerekenler (vanilla sırasıyla)."""
        c = self.conn
        brand = PacketWriter().write_string(c.cfg.brand).getvalue()
        await c.send(ConfigSendPluginMessage("minecraft:brand", brand))
        await c.send(FeatureFlags(["minecraft:vanilla"]))

        registries = c.server.registries
        for pkt in registries.registry_data_packets():
            await c.send(pkt)
        await c.send(registries.tags_packet())

        await c.send(ConfigFinish())
        c.log.debug("Yapılandırma paketleri gönderildi, istemcinin onayı bekleniyor")

    async def on_client_information(self, p: ConfigClientInformation) -> None:
        self.conn.client_info = p
        self.conn.log.info(
            "İstemci ayarları: dil=%s, görüş mesafesi=%d chunk, ana el=%s",
            p.locale, p.view_distance, "sağ" if p.main_hand else "sol",
        )

    async def on_plugin_message(self, p: ConfigPluginMessage) -> None:
        if p.channel == "minecraft:brand":
            brand = PacketReader(p.data).read_string(256)
            self.conn.log.info("İstemci markası: %s", brand)
        else:
            self.conn.log.debug("Bilinmeyen plugin kanalı: %s", p.channel)

    async def on_finish_ack(self, p: ConfigFinishAck) -> None:
        c = self.conn
        c.log.info("Yapılandırma tamamlandı, PLAY aşamasına geçiliyor")
        c.set_state(State.PLAY)
        await c.play.begin()

    async def on_ignored(self, p) -> None:
        pass

    async def on_known_packs(self, p: ClientKnownPacks) -> None:
        self.conn.log.debug("Client known packs: %d", len(p.packs))

    async def on_cookie_response(self, p: ConfigCookieResponse) -> None:
        events = self.conn.server.events
        if events.has(CookieResponseEvent):
            await events.emit(CookieResponseEvent(self.conn, p.key, p.value))

    async def on_resource_pack_status(self, p: ConfigResourcePackStatus) -> None:
        events = self.conn.server.events
        if events.has(ResourcePackStatusEvent):
            await events.emit(ResourcePackStatusEvent(self.conn, p.uuid, p.result))
