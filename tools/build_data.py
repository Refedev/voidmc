#!/usr/bin/env python3
"""
Sürüme bağlı verileri üretir (internet gerekir, sadece geliştirici aracıdır):

  mcserver/protocol/packet_ids.py   -> her durum/yön için paket ID <-> isim tabloları
  mcserver/data/registries.json     -> resmi sunucunun gönderdiği Registry Data (tipli NBT-JSON)
  mcserver/data/tags.json           -> Update Tags paketi için çözülmüş etiketler (ID'lerle)

Kaynaklar:
  * PrismarineJS/minecraft-data  (protocol.json, loginPacket.json, blocks/items/entities.json)
  * misode/mcmeta                (<sürüm>-data etiketi: data/minecraft/tags/**)

Kullanım:
  python tools/build_data.py 26.1
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MD_URL = "https://raw.githubusercontent.com/PrismarineJS/minecraft-data/master/data/pc/{version}/{file}"
MCMETA_TAR_URL = "https://codeload.github.com/misode/mcmeta/tar.gz/refs/tags/{version}-data"

# minecraft-data "handshaking" diyor, biz "handshake" diyoruz.
STATE_NAMES = {
    "handshaking": "handshake",
    "status": "status",
    "login": "login",
    "configuration": "configuration",
    "play": "play",
}
DIRECTIONS = {"toServer": "serverbound", "toClient": "clientbound"}

# Fluid kayıt sırası sabittir (Fluids.java): empty, flowing_water, water, flowing_lava, lava
FLUID_ORDER = ["empty", "flowing_water", "water", "flowing_lava", "lava"]


def fetch(url: str) -> bytes:
    print(f"  GET {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "mc-void-server-build-data"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def fetch_json(url: str):
    return json.loads(fetch(url).decode("utf-8"))


# --------------------------------------------------------------------------- paket ID tablosu
def build_packet_ids(version: str, protocol: dict, version_info: dict) -> None:
    out: dict[str, dict[str, dict[int, str]]] = {}
    for md_state, state in STATE_NAMES.items():
        out[state] = {}
        for md_dir, direction in DIRECTIONS.items():
            table: dict[int, str] = {}
            packet_type = protocol[md_state][md_dir]["types"].get("packet")
            if packet_type:
                mappings = packet_type[1][0]["type"][1]["mappings"]
                for hex_id, name in mappings.items():
                    table[int(hex_id, 16)] = name
            out[state][direction] = dict(sorted(table.items()))

    lines = [
        '"""',
        "OTOMATİK ÜRETİLDİ: tools/build_data.py -- elle düzenlemeyin.",
        "",
        "Her (durum, yön) çifti için paket ID -> isim tablosu.",
        "İsimler PrismarineJS/minecraft-data'dan gelir (Mojang'ın iç adları değildir).",
        '"""',
        "",
        f'MINECRAFT_VERSION = "{version_info["minecraftVersion"]}"',
        f"PROTOCOL_VERSION = {version_info['version']}",
        "",
        "PACKET_NAMES = {",
    ]
    for state, dirs in out.items():
        lines.append(f'    "{state}": {{')
        for direction, table in dirs.items():
            lines.append(f'        "{direction}": {{')
            for pid, name in table.items():
                lines.append(f'            0x{pid:02X}: "{name}",')
            lines.append("        },")
        lines.append("    },")
    lines.append("}")
    path = ROOT / "mcserver" / "protocol" / "packet_ids.py"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    total = sum(len(t) for d in out.values() for t in d.values())
    print(f"  -> {path.relative_to(ROOT)} ({total} paket adı)")


# --------------------------------------------------------------------------- registry verisi
def build_registries(login_packet: dict) -> list[dict]:
    codec = login_packet["dimensionCodec"]
    registries = []
    for reg_id, reg in codec.items():
        registries.append(
            {
                "id": reg["id"],
                "entries": [{"key": e["key"], "value": e.get("value")} for e in reg["entries"]],
            }
        )
    path = ROOT / "mcserver" / "data" / "registries.json"
    path.write_text(json.dumps({"registries": registries}, separators=(",", ":")), encoding="utf-8")
    n = sum(len(r["entries"]) for r in registries)
    print(f"  -> {path.relative_to(ROOT)} ({len(registries)} registry, {n} giriş, {path.stat().st_size // 1024} KiB)")
    return registries


# --------------------------------------------------------------------------- etiketler
def strip_ns(name: str) -> str:
    return name[len("minecraft:"):] if name.startswith("minecraft:") else name


def build_tags(version: str, registries: list[dict]) -> None:
    # reg_id -> [giriş adları] (ID = indeks). Dinamik registry'lerde sıra, gönderdiğimiz sıradır.
    id_lists: dict[str, list[str]] = {}
    for reg in registries:
        id_lists[reg["id"]] = [e["key"] for e in reg["entries"]]

    # Statik registry'ler: minecraft-data ID sırasıyla.
    blocks = sorted(fetch_json(MD_URL.format(version=version, file="blocks.json")), key=lambda x: x["id"])
    items = sorted(fetch_json(MD_URL.format(version=version, file="items.json")), key=lambda x: x["id"])
    entities = sorted(fetch_json(MD_URL.format(version=version, file="entities.json")), key=lambda x: x["id"])
    id_lists["minecraft:block"] = ["minecraft:" + b["name"] for b in blocks]
    id_lists["minecraft:item"] = ["minecraft:" + i["name"] for i in items]
    id_lists["minecraft:entity_type"] = ["minecraft:" + e["name"] for e in entities]
    id_lists["minecraft:fluid"] = ["minecraft:" + f for f in FLUID_ORDER]

    # registry yolu ("worldgen/biome") -> registry id ("minecraft:worldgen/biome")
    dir_to_reg = {strip_ns(rid): rid for rid in id_lists}
    dirs_longest_first = sorted(dir_to_reg, key=len, reverse=True)

    print("  mcmeta etiket arşivi indiriliyor...")
    raw = fetch(MCMETA_TAR_URL.format(version=version))
    tag_files: dict[str, dict[str, dict]] = {}  # reg_id -> tag_name -> json
    pat = re.compile(r"^[^/]+/data/minecraft/tags/(.+)\.json$")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for m in tar.getmembers():
            mt = pat.match(m.name)
            if not mt or not m.isfile():
                continue
            rel = mt.group(1)  # örn. "block/mineable/axe" veya "worldgen/biome/is_overworld"
            for d in dirs_longest_first:
                if rel.startswith(d + "/"):
                    reg_id = dir_to_reg[d]
                    tag_name = "minecraft:" + rel[len(d) + 1:]
                    tag_files.setdefault(reg_id, {})[tag_name] = json.load(tar.extractfile(m))
                    break

    result: dict[str, dict[str, list[int]]] = {}
    for reg_id in sorted(tag_files):
        names = id_lists[reg_id]
        index = {n: i for i, n in enumerate(names)}
        defs = tag_files[reg_id]
        cache: dict[str, list[int]] = {}

        def resolve(tag: str, stack: tuple[str, ...]) -> list[int]:
            if tag in cache:
                return cache[tag]
            if tag in stack or tag not in defs:
                return []
            ids: list[int] = []
            for v in defs[tag].get("values", []):
                if isinstance(v, dict):
                    v = v["id"]
                if v.startswith("#"):
                    sub = resolve(v[1:], stack + (tag,))
                    ids.extend(i for i in sub if i not in ids)
                elif v in index:
                    if index[v] not in ids:
                        ids.append(index[v])
                # Bilinmeyen giriş: (ör. bu sürümde olmayan) sessizce atlanır.
            cache[tag] = ids
            return ids

        result[reg_id] = {tag: resolve(tag, ()) for tag in sorted(defs)}

    path = ROOT / "mcserver" / "data" / "tags.json"
    path.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
    n_tags = sum(len(v) for v in result.values())
    print(f"  -> {path.relative_to(ROOT)} ({len(result)} registry, {n_tags} etiket, {path.stat().st_size // 1024} KiB)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("version", help="Minecraft sürümü, örn. 26.1")
    args = ap.parse_args()
    v = args.version

    print(f"[1/3] Paket ID tabloları ({v})")
    version_info = fetch_json(MD_URL.format(version=v, file="version.json"))
    protocol = fetch_json(MD_URL.format(version=v, file="protocol.json"))
    build_packet_ids(v, protocol, version_info)

    print("[2/3] Registry verisi")
    login_packet = fetch_json(MD_URL.format(version=v, file="loginPacket.json"))
    registries = build_registries(login_packet)

    print("[3/3] Etiketler (tags)")
    build_tags(v, registries)
    print("Bitti.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"HATA: {exc}", file=sys.stderr)
        raise
