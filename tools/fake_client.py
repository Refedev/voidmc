#!/usr/bin/env python3
"""
Gerçek Minecraft istemcisi olmadan sunucuyu sınar.

Sunucuyu ayrı bir terminalde başlatın, sonra:
    python tools/fake_client.py            # status + giriş + chunk akışı + keep-alive testi
    python tools/fake_client.py --quick    # keep-alive beklemeden

Bu betik paketleri sunucunun yazma koduna GÜVENMEDEN, protokol tanımına göre kendi başına ayrıştırır
(chunk bölümleri, registry NBT'leri, ışık dizileri ...). Bir alan düzeni yanlışsa burada "okunmadan kalan bayt"
ya da "yetersiz buffer" hatası olarak görünür.
"""
from __future__ import annotations

import argparse
import socket
import struct
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcserver.protocol.buffer import PacketReader, PacketWriter  # noqa: E402
from mcserver.protocol.packet_ids import PACKET_NAMES, PROTOCOL_VERSION  # noqa: E402
from mcserver.protocol.packets.play import KeepAlive, KeepAliveResponse  # noqa: E402

PLAY_S2C = PACKET_NAMES["play"]["clientbound"]
CONF_S2C = PACKET_NAMES["configuration"]["clientbound"]


def ok(msg: str) -> None:
    print(f"  \033[32mOK\033[0m   {msg}")


def fail(msg: str) -> None:
    print(f"  \033[31mHATA\033[0m {msg}")
    sys.exit(1)


class Client:
    def __init__(self, host: str, port: int) -> None:
        self.sock = socket.create_connection((host, port), timeout=15)
        self.threshold = -1
        self.play_state = False
        self.keepalives = 0
        self.last_keepalive = None

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("sunucu bağlantıyı kapattı")
            buf += chunk
        return buf

    def _varint(self) -> int:
        result = 0
        for i in range(5):
            b = self._recv(1)[0]
            result |= (b & 0x7F) << (7 * i)
            if not b & 0x80:
                return result
        raise ValueError("VarInt çok uzun")

    def send(self, packet_id: int, body: bytes = b"") -> None:
        raw = PacketWriter().write_varint(packet_id).getvalue() + body
        if self.threshold >= 0:
            if len(raw) >= self.threshold:
                data = PacketWriter().write_varint(len(raw)).getvalue() + zlib.compress(raw)
            else:
                data = b"\x00" + raw
        else:
            data = raw
        self.sock.sendall(PacketWriter().write_varint(len(data)).getvalue() + data)

    def recv(self) -> tuple[int, PacketReader]:
        length = self._varint()
        payload = self._recv(length)
        if self.threshold >= 0:
            r = PacketReader(payload)
            data_len = r.read_varint()
            payload = payload[r.pos:] if data_len == 0 else zlib.decompress(payload[r.pos:])
        r = PacketReader(payload)
        packet_id = r.read_varint()
        if self.play_state and packet_id == KeepAlive.ID:
            if r.remaining() != 8:
                raise ValueError('invalid keep-alive payload')
            position = r.pos
            keepalive_id = r.read_long()
            r.pos = position  # Callers still receive the original body.
            self.send(KeepAliveResponse.ID, struct.pack('>q', keepalive_id))
            self.keepalives += 1
            self.last_keepalive = keepalive_id
        return packet_id, r


# ----------------------------------------------------------------------------- ayrıştırıcılar
def skip_nbt_payload(r: PacketReader, tag: int) -> None:
    if tag in (1,):
        r.read_bytes(1)
    elif tag == 2:
        r.read_bytes(2)
    elif tag in (3, 5):
        r.read_bytes(4)
    elif tag in (4, 6):
        r.read_bytes(8)
    elif tag == 7:
        r.read_bytes(r.read_int())
    elif tag == 8:
        r.read_bytes(r.read_ushort())
    elif tag == 9:
        et, n = r.read_ubyte(), r.read_int()
        for _ in range(n):
            skip_nbt_payload(r, et)
    elif tag == 10:
        while True:
            t = r.read_ubyte()
            if t == 0:
                break
            r.read_bytes(r.read_ushort())  # ad
            skip_nbt_payload(r, t)
    elif tag == 11:
        r.read_bytes(4 * r.read_int())
    elif tag == 12:
        r.read_bytes(8 * r.read_int())
    else:
        raise ValueError(f"bilinmeyen NBT etiketi {tag}")


def skip_network_nbt(r: PacketReader) -> int:
    tag = r.read_ubyte()  # kök etiketin ADI yok
    if tag != 0:
        skip_nbt_payload(r, tag)
    return tag


def parse_container(r: PacketReader, size: int) -> tuple[str, int]:
    bits = r.read_ubyte()
    if bits == 0:
        return "tek", r.read_varint()
    n = 0
    if bits <= (8 if size == 4096 else 3):
        n = r.read_varint()
        for _ in range(n):
            r.read_varint()
    per_long = 64 // bits
    longs = -(-size // per_long)
    r.read_bytes(8 * longs)
    return f"palet({n})/{bits}bit", n


def parse_bitset(r: PacketReader) -> int:
    n = r.read_varint()
    v = 0
    for i in range(n):
        v |= struct.unpack(">Q", r.read_bytes(8))[0] << (64 * i)
    return v


def parse_chunk(r: PacketReader, sections: int) -> dict:
    x, z = r.read_int(), r.read_int()
    for _ in range(r.read_varint()):  # heightmaps
        r.read_varint()
        for _ in range(r.read_varint()):
            r.read_long()
    data = PacketReader(r.read_byte_array())
    kinds = []
    nonair = 0
    for _ in range(sections):
        nonair += data.read_short()
        fluids = data.read_short()
        if not 0 <= fluids <= 4096:
            fail("invalid 26.1 fluid count")
        kinds.append(parse_container(data, 4096)[0])
        parse_container(data, 64)
    if data.remaining():
        fail(f"chunk bölümlerinden {data.remaining()} bayt artık")
    block_entities = r.read_varint()
    if block_entities < 0:
        fail("negatif block entity sayısı")
    for _ in range(block_entities):
        r.read_ubyte()
        r.read_short()
        r.read_varint()
        if skip_network_nbt(r) not in (0, 10):
            fail("block entity NBT compound bekleniyordu")
    sky, blk, esky, eblk = (parse_bitset(r) for _ in range(4))
    sky_arrays = [r.read_byte_array() for _ in range(r.read_varint())]
    blk_arrays = [r.read_byte_array() for _ in range(r.read_varint())]
    if r.remaining():
        fail(f"chunk paketinde {r.remaining()} bayt artık")
    if any(len(a) != 2048 for a in sky_arrays + blk_arrays):
        fail("ışık dizisi 2048 bayt değil")
    if bin(sky).count("1") != len(sky_arrays) or bin(blk).count("1") != len(blk_arrays):
        fail("ışık maskesi ile dizi sayısı uyuşmuyor")
    return {"x": x, "z": z, "nonair": nonair, "kinds": set(kinds), "sky": len(sky_arrays), "empty_blk": bin(eblk).count("1")}


def parse_player_info(r):
    flags = r.read_ubyte()
    count = r.read_varint()
    for _ in range(count):
        r.read_bytes(16)
        if flags & 1:
            r.read_string()
            for _ in range(r.read_varint()):
                r.read_string(); r.read_string()
                if r.read_bool(): r.read_string()
        if flags & 2:
            if r.read_bool():
                r.read_bytes(16); r.read_long(); r.read_byte_array(); r.read_byte_array()
        if flags & 4: r.read_varint()
        if flags & 8: r.read_varint()
        if flags & 16: r.read_varint()
        if flags & 32 and r.read_bool(): skip_network_nbt(r)
        if flags & 128: r.read_varint()
        if flags & 64: r.read_bool()
    if r.remaining(): fail("player info trailing bytes")
    return count


def parse_player_metadata(r):
    entity_id = r.read_varint()
    while True:
        key = r.read_ubyte()
        if key == 255: break
        kind = r.read_varint()
        if kind == 0: r.read_byte()
        elif kind == 3: r.read_float()
        elif kind == 8: r.read_bool()
        elif kind in (1, 20, 23, 28, 30, 42): r.read_varint()
        else: fail(f"unexpected demo metadata type {kind}")
    if r.remaining(): fail("player metadata trailing bytes")
    return entity_id


# ----------------------------------------------------------------------------- testler
def test_status(host: str, port: int) -> None:
    print("[1] STATUS (sunucu listesi ping'i)")
    c = Client(host, port)
    c.send(0x00, PacketWriter().write_varint(PROTOCOL_VERSION).write_string(host).write_ushort(port).write_varint(1).getvalue())
    c.send(0x00)  # Status Request
    pid, r = c.recv()
    if pid != 0x00:
        fail(f"status response 0x00 bekleniyordu, 0x{pid:02X} geldi")
    text = r.read_string()
    ok(f"status cevabı: {text}")
    c.send(0x01, struct.pack(">q", 123456789))
    pid, r = c.recv()
    if pid != 0x01 or r.read_long() != 123456789:
        fail("ping cevabı yanlış")
    ok("ping -> pong")
    c.sock.close()


def test_login_and_play(host: str, port: int, wait_keepalive: bool, name: str, *, unrestricted_movement=False) -> None:
    print("[2] LOGIN -> CONFIGURATION -> PLAY")
    c = Client(host, port)
    c.send(0x00, PacketWriter().write_varint(PROTOCOL_VERSION).write_string(host).write_ushort(port).write_varint(2).getvalue())
    c.send(0x00, PacketWriter().write_string(name).write_bytes(b"\x00" * 16).getvalue())  # Login Start

    pid, r = c.recv()
    if pid != 0x03:
        fail(f"Set Compression (0x03) bekleniyordu, 0x{pid:02X}")
    c.threshold = r.read_varint()
    ok(f"sıkıştırma eşiği={c.threshold}")

    pid, r = c.recv()
    if pid != 0x02:
        fail(f"Login Success (0x02) bekleniyordu, 0x{pid:02X}")
    uuid_bytes, uname, nprops = r.read_bytes(16), r.read_string(), r.read_varint()
    if r.remaining():
        fail("Login Success'te artık bayt var")
    ok(f"login success: {uname} uuid={uuid_bytes.hex()} props={nprops}")

    c.send(0x03)  # Login Acknowledged

    # --- CONFIGURATION: istemci bilgisi + marka gönder
    c.send(0x00, (PacketWriter().write_string("tr_tr").write_byte(4).write_varint(0).write_bool(True)
                  .write_ubyte(0x7F).write_varint(1).write_bool(False).write_bool(True).write_varint(0).getvalue()))
    c.send(0x02, PacketWriter().write_string("minecraft:brand").write_string("fake-client").getvalue())

    registries, entries, tags_regs, tags_total = [], 0, 0, 0
    while True:
        pid, r = c.recv()
        name_ = CONF_S2C.get(pid, f"0x{pid:02X}")
        if name_ == "custom_payload":
            ch = r.read_string()
            ok(f"config: custom_payload kanal={ch}")
        elif name_ == "feature_flags":
            n = r.read_varint()
            flags = [r.read_string() for _ in range(n)]
            ok(f"config: feature_flags {flags}")
        elif name_ == "registry_data":
            rid = r.read_string()
            n = r.read_varint()
            for _ in range(n):
                r.read_string()
                if r.read_bool():
                    skip_network_nbt(r)
            if r.remaining():
                fail(f"registry_data {rid}: {r.remaining()} bayt artık")
            registries.append(rid)
            entries += n
        elif name_ == "tags":
            for _ in range(r.read_varint()):
                r.read_string()
                for _ in range(r.read_varint()):
                    r.read_string()
                    for _ in range(r.read_varint()):
                        r.read_varint()
                    tags_total += 1
                tags_regs += 1
            if r.remaining():
                fail(f"tags: {r.remaining()} bayt artık")
        elif name_ == "finish_configuration":
            break
        else:
            fail(f"config'te beklenmeyen paket: {name_}")
    ok(f"config: {len(registries)} registry / {entries} giriş, {tags_regs} etiket registry'si / {tags_total} etiket")
    if "minecraft:dimension_type" not in registries or "minecraft:worldgen/biome" not in registries:
        fail("dimension_type / biome registry'si eksik")
    c.send(0x03)  # Finish Configuration (serverbound)
    c.play_state = True

    # --- PLAY
    seen, chunks, teleport_id, batches = {}, [], None, 0
    deadline = time.time() + 20
    got_batch_end = False
    expected_chunks = None
    acknowledged_chunks = 0
    while time.time() < deadline and not (got_batch_end and teleport_id is not None and expected_chunks is not None and len(chunks) >= expected_chunks and acknowledged_chunks >= expected_chunks):
        pid, r = c.recv()
        n = PLAY_S2C.get(pid, f"0x{pid:02X}")
        seen[n] = seen.get(n, 0) + 1
        if n == "login":
            eid, hc = r.read_int(), r.read_bool()
            names = [r.read_string() for _ in range(r.read_varint())]
            maxp, vd, sd = r.read_varint(), r.read_varint(), r.read_varint()
            expected_chunks = (2 * min(4, vd) + 1) ** 2
            r.read_bool(); r.read_bool(); r.read_bool()
            dim, dname, seed, gm, pgm = r.read_varint(), r.read_string(), r.read_long(), r.read_byte(), r.read_ubyte()
            dbg, flat, has_death = r.read_bool(), r.read_bool(), r.read_bool()
            cd, sea, secure = r.read_varint(), r.read_varint(), r.read_bool()
            if r.remaining() or has_death:
                fail("login paketi düzeni yanlış")
            ok(f"play: login entity={eid} dünya={names} dim_type={dim} gamemode={gm} view={vd} sea={sea}")
        elif n == "position":
            teleport_id = r.read_varint()
            vals = [r.read_double() for _ in range(6)] + [r.read_float(), r.read_float()]
            spawn = tuple(vals[:3])
            flags = struct.unpack(">I", r.read_bytes(4))[0]
            if r.remaining():
                fail("position paketinde artık bayt")
            ok(f"play: position tp={teleport_id} xyz={vals[:3]}")
            c.send(0x00, PacketWriter().write_varint(teleport_id).getvalue())  # teleport confirm
        elif n == "map_chunk":
            chunks.append(parse_chunk(r, 24))
        elif n == "chunk_batch_finished":
            got_batch_end = True
            batches += 1
            size = r.read_varint()
            acknowledged_chunks += size
            c.send(0x0B, struct.pack(">f", 7.0))  # chunk_batch_received
            ok(f"play: chunk batch bitti ({size} chunk)")
        elif n == "update_view_position":
            ok(f"play: set center chunk ({r.read_varint()}, {r.read_varint()})")
        elif n == "update_time":
            age, cnt = r.read_long(), r.read_varint()
            for _ in range(cnt):
                cid, ticks, part, rate = r.read_varint(), r.read_varlong(), r.read_float(), r.read_float()
            ok(f"play: update_time clock={cid} ticks={ticks} rate={rate}")
        elif n == "game_state_change":
            ok(f"play: game event {r.read_ubyte()} = {r.read_float()}")
        elif n == "abilities":
            ok(f"play: abilities flags=0x{r.read_byte() & 0xFF:02X}")
        elif n == "player_info":
            ok(f"play: {parse_player_info(r)} Tab profile parsed")
        elif n == "entity_metadata":
            ok(f"play: entity metadata entity={parse_player_metadata(r)}")
        elif n == "window_items":
            window, state = r.read_varint(), r.read_varint()
            count = r.read_varint()
            if window != 0 or count != 46:
                fail("unexpected creative inventory layout")
            for _ in range(count+1):  # inventory + carried cursor
                item_count = r.read_varint()
                if item_count:
                    r.read_varint()
                    if r.read_varint() or r.read_varint():
                        fail("demo inventory must use canonical components")
            if r.remaining(): fail("inventory trailing bytes")
            ok("play: 46-slot creative inventory parsed")
        elif n == "held_item_slot":
            if not 0 <= r.read_varint() <= 8 or r.remaining():
                fail("invalid 26.1 selected hotbar slot")
        elif n == "system_chat":
            ok("play: system_chat alındı")
    if not chunks:
        fail("hiç chunk gelmedi")
    platform = [ch for ch in chunks if ch["nonair"]]
    ok(f"{len(chunks)} chunk ayrıştırıldı, blok içeren: {[(ch['x'], ch['z'], ch['nonair']) for ch in platform]}")
    c.send(0x2C)  # player_loaded
    # Movement starts after all chunk batches are ACKed, like a loaded client;
    # echoing each initial correction before terrain ACK creates a fake loop.
    c.send(0x1F, struct.pack('>dddffB',*spawn,0.,0.,1))

    # Transport-only mode tests a large synthetic jump. The regular demo must
    # correct this input; it is not a physically valid movement of 100 blocks.
    c.send(0x1F, struct.pack(">dddffB", *( (100.5,64.,.5) if unrestricted_movement else (spawn[0]+100.,spawn[1],spawn[2]) ), 0.,0.,1))
    new_chunks, unloads, center = 0, 0, None
    t_end = time.time() + 5
    got_center = False
    while time.time() < t_end:
        pid, r = c.recv()
        n = PLAY_S2C.get(pid, f"0x{pid:02X}")
        if n == "position" and not unrestricted_movement:
            identity=r.read_varint();position=tuple(r.read_double() for _ in range(3))
            velocity=tuple(r.read_double() for _ in range(3));rotation=r.read_float(),r.read_float();flags=r.read_int()
            if position!=spawn or velocity!=(0.,0.,0.) or flags!=0 or r.remaining():
                fail("geçersiz hareketin konum düzeltmesi yanlış")
            c.send(0,PacketWriter().write_varint(identity).getvalue())
            # A small ordinary step stays inside the spawn block footprint.
            c.send(0x1F,struct.pack('>dddffB',spawn[0]+.05,spawn[1],spawn[2],*rotation,1))
            ok("100 blokluk geçersiz hareket düzeltildi; teleport onaylandı")
            break
        elif n == "update_view_position":
            center = (r.read_varint(), r.read_varint())
            got_center = True
        elif n == "map_chunk":
            parse_chunk(r, 24)
            new_chunks += 1
        elif n == "unload_chunk":
            unloads += 1
        elif n == "chunk_batch_finished":
            c.send(0x0B, struct.pack(">f", 7.0))
            if got_center and new_chunks >= min(6, 2 * min(4, vd) + 1) * (2 * min(4, vd) + 1):
                break
    else:
        fail("hareket cevabı gelmedi")
    if unrestricted_movement and (center != (6, 0) or new_chunks == 0 or unloads == 0):
        fail(f"chunk akışı beklenen gibi değil: merkez={center} yeni={new_chunks} boşaltılan={unloads}")
    if unrestricted_movement:ok(f"hareket sonrası: merkez={center}, +{new_chunks} chunk, -{unloads} chunk")

    # --- sohbet: bir mesaj yaz, system_chat bekle
    msg = PacketWriter().write_string("merhaba void").write_long(int(time.time() * 1000)).write_long(0)
    msg.write_bool(False).write_varint(0).write_bytes(b"\x00\x00\x00").write_ubyte(0)
    c.send(0x09, msg.getvalue())
    t_end = time.time() + 3
    while time.time() < t_end:
        pid, r = c.recv()
        if PLAY_S2C.get(pid) == "system_chat":
            ok("sohbet mesajı sunucuya ulaştı ve yayınlandı")
            break
    else:
        fail("sohbet cevabı gelmedi")

    if wait_keepalive:
        print("    keep-alive kontrol ediliyor (en fazla ~14 sn)...")
        t_end = time.time() + 14
        while not c.keepalives and time.time() < t_end:
            c.recv()  # recv() answers during loading, movement, chat and idle.
        if not c.keepalives:
            fail("keep-alive gelmedi")
        ok(f"keep-alive id={c.last_keepalive} cevaplandı (toplam {c.keepalives})")

    c.sock.close()
    print(f"    play'de görülen paketler: {seen}")


def test_wrong_protocol(host: str, port: int) -> None:
    print("[3] Yanlış protokol sürümü -> düzgün kopma mesajı")
    c = Client(host, port)
    c.send(0x00, PacketWriter().write_varint(PROTOCOL_VERSION - 1).write_string(host).write_ushort(port).write_varint(2).getvalue())
    c.send(0x00, PacketWriter().write_string("Eski").write_bytes(b"\x00" * 16).getvalue())
    pid, r = c.recv()
    if pid != 0x00:
        fail(f"login disconnect (0x00) bekleniyordu, 0x{pid:02X}")
    ok(f"kopma sebebi: {r.read_string()[:90]}")
    c.sock.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=25565)
    ap.add_argument("--name", default="TestBot")
    ap.add_argument("--quick", action="store_true", help="keep-alive testini atla")
    ap.add_argument("--unrestricted-movement", action="store_true", help="sunucu --no-player-motion ile çalışıyorsa sentetik chunk sıçramasını test et")
    a = ap.parse_args()
    test_status(a.host, a.port)
    test_login_and_play(a.host, a.port, not a.quick, a.name, unrestricted_movement=a.unrestricted_movement)
    test_wrong_protocol(a.host, a.port)
    print("\n\033[32mTüm testler geçti.\033[0m")


if __name__ == "__main__":
    main()
