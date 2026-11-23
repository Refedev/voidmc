"""CONFIGURATION durumu işleyicisi: registry'leri ve etiketleri gönderir, sonra PLAY'e geçer."""
from __future__ import annotations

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
