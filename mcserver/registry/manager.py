"""
Registry (kayıt defteri) yöneticisi.

Minecraft 1.20.2+ istemcisi, CONFIGURATION aşamasında sunucudan dinamik registry'leri bekler:
dimension_type, worldgen/biome, damage_type, painting_variant, ... (26.1'de ayrıca timeline, world_clock,
dialog, *_variant, *_sound_variant ...). Bunlar olmadan istemci Play'e geçemez.

Önemli: bir girişin NUMARASI, o registry paketindeki SIRASIDIR. Örneğin Join Game paketindeki
"dimension type id" veya chunk içindeki "biome id" bu sıraya göre hesaplanır. Bu yüzden sırayı değiştirmiyoruz;
index_of() her zaman gönderdiğimiz sıraya göre cevap verir.

Veri, resmi 26.1 sunucusunun gönderdiği registry'lerin kaydıdır (tools/build_data.py üretir).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType

from ..log import get_logger
from ..protocol import nbt
from ..protocol.packets.configuration import RegistryData, UpdateTags

log = get_logger("registry")


class RegistryManager:
    def __init__(self, data_dir: Path) -> None:
        reg_file = data_dir / "registries.json"
        tag_file = data_dir / "tags.json"
        if not reg_file.exists() or not tag_file.exists():
            raise FileNotFoundError(
                f"{data_dir} içinde registries.json / tags.json yok. Üretmek için:  python tools/build_data.py 26.1"
            )

        self._reg_file = reg_file
        raw = json.loads(reg_file.read_text(encoding="utf-8"))["registries"]
        self._order: list[str] = []
        self._nodes: dict[str, dict[str, nbt.Node]] = {}
        self._index: dict[str, dict[str, int]] = {}
        self._packets: list[RegistryData] = []

        for reg in raw:
            rid = reg["id"]
            self._order.append(rid)
            if rid == "minecraft:dimension_type":
                self._nodes[rid] = {e["key"]: e["value"] for e in reg["entries"]}
            self._index[rid] = {e["key"]: i for i, e in enumerate(reg["entries"])}
            entries = [(e["key"], nbt.encode_network_nbt(e["value"]) if e["value"] is not None else None) for e in reg["entries"]]
            self._packets.append(RegistryData(rid, entries))

        self._tags: dict[str, dict[str, list[int]]] = json.loads(tag_file.read_text(encoding="utf-8"))

        total = sum(len(p.entries) for p in self._packets)
        log.info("Registry verisi yüklendi: %d registry, %d giriş, %d etiket kümesi", len(self._packets), total, len(self._tags))
        for p in self._packets:
            log.debug("  registry %-34s %3d giriş", p.registry_id, len(p.entries))

    # -- sorgular
    def index_of(self, registry_id: str, key: str) -> int:
        try:
            return self._index[registry_id][key]
        except KeyError:
            raise KeyError(f"Registry girişi bulunamadı: {registry_id} / {key}") from None

    def indices(self,registry_id):
        """Read-only shared registry ordering; never duplicate the NBT tree."""
        return MappingProxyType(self._index[registry_id])

    def entry(self, registry_id: str, key: str) -> nbt.Node:
        cached = self._nodes.get(registry_id)
        if cached is not None:
            return cached[key]
        # Cold-path metadata lookup: do not retain a second full registry tree.
        self.index_of(registry_id, key)  # validate before disk IO
        raw = json.loads(self._reg_file.read_text(encoding="utf-8"))["registries"]
        for registry in raw:
            if registry["id"] == registry_id:
                return next(e["value"] for e in registry["entries"] if e["key"] == key)
        raise KeyError((registry_id, key))

    # -- gönderilecek paketler
    def registry_data_packets(self) -> list[RegistryData]:
        return self._packets

    def tags_packet(self) -> UpdateTags:
        return UpdateTags(self._tags)
