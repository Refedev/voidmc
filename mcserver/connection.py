"""
Bir istemci bağlantısı: çerçeveleme (length-prefix), sıkıştırma, durum makinesi ve paket dağıtımı.

Okuma akışı:   TCP bayt akışı -> [uzunluk][(sıkıştırma başlığı)][id][gövde]
Sonra          (state, SERVERBOUND, id) -> paket sınıfı -> o durumun handler'ı

State değişimi (set_state) bir sonraki paketin okunuşundan ÖNCE olur; bu yüzden istemci, örneğin
Login Acknowledged'in hemen ardından Configuration paketleri gönderse bile doğru tablo kullanılır.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import sys
import zlib

from .handlers import (
    ConfigurationHandler,
    HandshakeHandler,
    Handler,
    LoginHandler,
    PlayHandler,
    StatusHandler,
)
from .log import TRACE, ConnectionLogger, hexdump
from .events import PacketReceiveEvent, RawPacketEvent
from .protocol import packets as _packets  # noqa: F401  (kayıt defterini doldurur)
from .protocol import nbt
from .protocol.buffer import PacketReader, PacketWriter, ProtocolError, encode_varint
from .protocol.packet import Packet, lookup, packet_name
from .protocol.packets.configuration import ConfigDisconnect
from .protocol.packets.login import LoginDisconnect
from .protocol.packets.play import PlayDisconnect
from .protocol.state import Direction, State

MAX_PACKET_LENGTH = 2 ** 21  # istemci -> sunucu için vanilla sınırı (3 baytlık VarInt)
MAX_UNCOMPRESSED = 8 * 1024 * 1024

_ids = itertools.count(1)


class Connection:
    __slots__ = ("server", "cfg", "reader", "writer", "id", "peer", "state", "compression_threshold",
                 "closing", "_disconnecting", "_send_lock", "_warned", "log", "packets_in", "packets_out",
                 "bytes_in", "bytes_out", "protocol_version", "server_address", "username", "uuid",
                 "client_info", "entity_id", "profile_properties", "_handler")
    def __init__(self, server, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.server = server
        self.cfg = server.cfg
        self.reader = reader
        self.writer = writer
        self.id = next(_ids)
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.state = State.HANDSHAKE
        self.compression_threshold = -1
        self.closing = False
        self._disconnecting = False
        self._send_lock = asyncio.Lock()
        self._warned: set[tuple[State, int]] = set()
        self.log = ConnectionLogger(self)

        # sayaçlar
        self.packets_in = self.packets_out = 0
        self.bytes_in = self.bytes_out = 0

        # handshake / login bilgileri
        self.protocol_version: int | None = None
        self.server_address: str | None = None
        self.username: str | None = None
        self.uuid = None
        self.client_info = None  # son Client Information paketi
        self.entity_id: int | None = None
        self.profile_properties: tuple = ()

        self._handler = HandshakeHandler(self)

    @property
    def play_joined(self) -> bool:
        return isinstance(self._handler, PlayHandler) and self._handler.joined

    @property
    def play(self) -> PlayHandler:
        if not isinstance(self._handler, PlayHandler):
            raise RuntimeError("connection is not in PLAY")
        return self._handler

    @property
    def configuration(self) -> ConfigurationHandler:
        if not isinstance(self._handler, ConfigurationHandler):
            raise RuntimeError("connection is not in CONFIGURATION")
        return self._handler

    # ------------------------------------------------------------------ yaşam döngüsü
    async def run(self) -> None:
        self.log.info("Yeni bağlantı")
        try:
            first = True
            while not self.closing:
                raw = await self._read_frame(allow_legacy=first)
                first = False
                if raw is None:  # eski tip ping, bağlantı kapatıldı
                    break
                await self._handle_frame(raw)
        except (asyncio.IncompleteReadError, ConnectionError):
            if not self.closing:
                self.log.info("İstemci bağlantıyı kapattı")
        except asyncio.TimeoutError:
            self.log.warning("Zaman aşımı: %.0f sn boyunca veri gelmedi", self.cfg.read_timeout)
            await self.disconnect("Timed out")
        except ProtocolError as exc:
            self.log.warning("Protokol hatası: %s", exc)
            await self.disconnect(f"Protokol hatası: {exc}")
        except asyncio.CancelledError:
            if self.state is State.PLAY and not self.closing and not self.server._closing:
                self.log.warning("PLAY oturumu iptal edildi (oyuncu=%s)", self.username)
            raise
        except Exception:  # noqa: BLE001
            self.log.exception("Beklenmeyen hata")
            await self.disconnect("Sunucu hatası (ayrıntı sunucu log'unda)")
        finally:
            try:
                await self._handler.on_close()
            except Exception:
                self.log.exception("Session cleanup failed")
            finally:
                self._handler._table.clear()
                await self.close()
            self.log.info(
                "Bağlantı bitti (alınan: %d paket/%d B, gönderilen: %d paket/%d B)",
                self.packets_in, self.bytes_in, self.packets_out, self.bytes_out,
            )

    def set_state(self, new_state: State) -> None:
        self.log.debug("DURUM GEÇİŞİ: %s -> %s", self.state.name, new_state.name)
        self._handler._table.clear()
        self.state = new_state
        handler_types = {
            State.HANDSHAKE: HandshakeHandler, State.STATUS: StatusHandler,
            State.LOGIN: LoginHandler, State.CONFIGURATION: ConfigurationHandler,
            State.PLAY: PlayHandler,
        }
        self._handler = handler_types[new_state](self)

    async def disconnect(self, reason: str) -> None:
        """Mevcut duruma uygun 'disconnect' paketini gönderip bağlantıyı kapatır."""
        if self._disconnecting or self.closing:
            return
        self._disconnecting = True
        self.log.info("Bağlantı sonlandırılıyor: %s", reason)
        try:
            if self.state is State.LOGIN:
                await self.send(LoginDisconnect(json.dumps({"text": reason}, ensure_ascii=False)))
            elif self.state is State.CONFIGURATION:
                await self.send(ConfigDisconnect(nbt.text_component(reason)))
            elif self.state is State.PLAY:
                await self.send(PlayDisconnect(nbt.text_component(reason)))
        except Exception:  # noqa: BLE001
            pass
        await self.close()

    async def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        if self.state is State.PLAY and not self._disconnecting and not self.server._closing:
            # Preserve the first closer. Once the socket is gone the reader
            # sees only EOF and cannot tell which module initiated shutdown.
            caller = sys._getframe(1)
            if caller.f_code is not Connection.run.__code__:
                error = sys.exception()
                log_close = self.log.warning if error is not None else self.log.info
                log_close(
                    "PLAY bağlantısı kapatıldı (%s.%s:%d, neden=%s, oyuncu=%s, chunk ACK bekliyor=%s)",
                    caller.f_globals.get("__name__"), caller.f_code.co_qualname, caller.f_lineno,
                    type(error).__name__ if error else "doğrudan kapatma",
                    self.username, self.play._awaiting_batch,
                )
            del caller
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 2)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ okuma
    async def _read_varint(self, first: int | None = None) -> int:
        result = 0
        for i in range(5):
            if i == 0 and first is not None:
                b = first
            else:
                b = (await self.reader.readexactly(1))[0]
            result |= (b & 0x7F) << (7 * i)
            if not b & 0x80:
                return result
        raise ProtocolError("Paket uzunluğu VarInt'i 5 bayttan uzun")

    async def _read_frame(self, allow_legacy: bool) -> bytes | None:
        timeout = self.cfg.read_timeout
        first_byte = await asyncio.wait_for(self.reader.readexactly(1), timeout)
        if allow_legacy and first_byte == b"\xfe":
            self.log.warning(
                "Eski (1.6 öncesi) sunucu listesi ping'i (ilk bayt 0xFE) alındı; desteklenmiyor, bağlantı kapatılıyor"
            )
            await self.close()
            return None

        length = await asyncio.wait_for(self._read_varint(first_byte[0]), timeout)
        if length <= 0 or length > MAX_PACKET_LENGTH:
            raise ProtocolError(f"Geçersiz paket uzunluğu: {length}")
        payload = await asyncio.wait_for(self.reader.readexactly(length), timeout)
        self.bytes_in += length

        if self.compression_threshold < 0:
            return payload
        r = PacketReader(payload)
        data_length = r.read_varint()
        if data_length == 0:  # eşiğin altında: sıkıştırılmamış
            return payload[r.pos:]
        if data_length < self.compression_threshold or data_length > MAX_UNCOMPRESSED:
            raise ProtocolError(f"Geçersiz sıkıştırılmamış boyut: {data_length}")
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(payload[r.pos:], data_length + 1)
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise ProtocolError("Invalid or oversized compressed packet")
        except zlib.error as exc:
            raise ProtocolError(f"zlib çözme hatası: {exc}") from exc
        if len(raw) != data_length:
            raise ProtocolError(f"Sıkıştırılmamış boyut uyuşmuyor: beklenen {data_length}, gelen {len(raw)}")
        return raw

    async def _handle_frame(self, raw: bytes) -> None:
        r = PacketReader(raw)
        packet_id = r.read_varint()
        self.packets_in += 1

        cls = lookup(self.state, Direction.SERVERBOUND, packet_id)
        name = packet_name(self.state, Direction.SERVERBOUND, packet_id)

        if cls is None:
            if self.server.events.has(RawPacketEvent):
                event = await self.server.events.emit(RawPacketEvent(self, packet_id, raw[r.pos:]))
                if event.handled:
                    return
            self._on_unimplemented(packet_id, name, raw[r.pos:])
            return

        try:
            packet = cls.read(r)
        except ProtocolError as exc:
            raise ProtocolError(f"{self.state.name}/{cls.__name__} (0x{packet_id:02X}) ayrıştırılamadı: {exc}") from exc

        self._log_packet(Direction.SERVERBOUND, packet_id, packet, raw)
        if r.remaining():
            self.log.warning(
                "%s (0x%02X): %d bayt okunmadan kaldı -- alan düzeni yanlış olabilir:\n%s",
                cls.__name__, packet_id, r.remaining(), hexdump(raw[r.pos:]),
            )
        if self.server.events.has(PacketReceiveEvent):
            event = await self.server.events.emit(PacketReceiveEvent(self, packet))
            if event.cancelled:
                return
        await self._handler.handle(packet)

    def _on_unimplemented(self, packet_id: int, name: str | None, body: bytes) -> None:
        label = f"0x{packet_id:02X} '{name}'" if name else f"0x{packet_id:02X} (bu sürümde tanımsız ID)"
        if self.state in (State.HANDSHAKE, State.STATUS, State.LOGIN):
            raise ProtocolError(f"{self.state.name} durumunda beklenmeyen paket: {label}")
        key = (self.state, packet_id)
        if key not in self._warned and len(self._warned) < 256:  # aynı paket için sadece ilk seferde yaz
            self._warned.add(key)
            self.log.debug("Uygulanmamış paket yok sayıldı: %s (%d bayt) [bu paket tipi için bir daha yazılmaz]", label, len(body))
        if self.log.isEnabledFor(TRACE):
            self.log.log(TRACE, "C->S UYGULANMAMIŞ %s\n%s", label, hexdump(body, 64))

    # ------------------------------------------------------------------ yazma
    async def send(self, packet: Packet) -> None:
        if self.closing:
            return
        frame = self._frame_for(packet)
        async with self._send_lock:
            if not self.closing:
                await self._write_frame(frame)

    async def send_packets(self, packets, *, on_written=None) -> None:
        """Flush a group once. The optional sync callback runs after write, before drain."""
        if self.closing:
            return
        seq = tuple(packets)
        if not seq:
            return
        if len(seq) == 1 and on_written is None:
            await self.send(seq[0])
            return
        state = self.state
        threshold = self.compression_threshold
        level = self.cfg.compression_level
        frame_cache = self.server.frame_cache
        frames: list[bytes | None] = [None] * len(seq)
        misses: list[tuple[int, Packet, tuple | None]] = []
        for idx, packet in enumerate(seq):
            if packet.STATE is not state:
                raise RuntimeError(
                    f"{type(packet).__name__} paketi {packet.STATE.name} durumuna ait ama bağlantı {state.name} durumunda"
                )
            cache_key = packet.cache_key()
            key = (threshold, level, cache_key) if cache_key is not None else None
            cached = frame_cache.get(key) if key is not None else None
            if cached is not None:
                frames[idx] = cached
            else:
                misses.append((idx, packet, key))
        workers = self.server.workers
        should_offload = (
            len(misses) >= 2
            and workers.network_enabled
            and threshold >= 0
            and (
                len(misses) >= 8
                or any(hasattr(p, "section_data") or hasattr(p, "light_data") for _, p, _ in misses)
            )
        )
        if should_offload:
            encoded = await workers.encode_frames([p for _, p, _ in misses], threshold, level)
            if self.closing or self.state is not state:
                return
            if self.compression_threshold != threshold or self.cfg.compression_level != level:
                frames = [self._frame_for(p) for p in seq]
                await self._write_group(state, b"".join(frames), on_written)
                return
            for (idx, _, key), (frame, raw_len) in zip(misses, encoded):
                frames[idx] = frame
                if key is not None:
                    frame_cache.put(key, frame, raw_len + len(frame))
        else:
            for idx, packet, key in misses:
                raw = self._encode_packet(packet)
                if threshold >= 0:
                    if len(raw) >= threshold:
                        body = encode_varint(len(raw)) + zlib.compress(raw, level)
                    else:
                        body = b"\x00" + raw
                else:
                    body = raw
                frame = encode_varint(len(body)) + body
                frames[idx] = frame
                if key is not None:
                    frame_cache.put(key, frame, len(raw) + len(frame))
        trace_on = self.log.isEnabledFor(TRACE)
        total_bytes = 0
        for packet, frame in zip(seq, frames):
            raw = self._encode_packet(packet) if trace_on else b""
            self._log_packet(Direction.CLIENTBOUND, packet.ID, packet, raw)
            total_bytes += len(frame)
        self.packets_out += len(seq)
        self.bytes_out += total_bytes
        await self._write_group(state, b"".join(frames), on_written)

    async def _write_group(self, state, payload, on_written):
        async with self._send_lock:
            if not self.closing and self.state is state:
                self.writer.write(payload)
                if on_written is not None:
                    on_written()
                await asyncio.wait_for(self.writer.drain(), self.cfg.write_timeout)

    async def send_bundle(self, packets) -> None:
        """Send Play packets atomically bracketed by bundle_delimiter frames."""
        if self.closing or self.state is not State.PLAY:
            return
        from .protocol.packets.protocol_extra import BundleDelimiter
        seq = tuple(packets)
        if not seq:
            return
        delim = BundleDelimiter()
        frames = (self._frame_for(delim), *(self._frame_for(p) for p in seq), self._frame_for(delim))
        async with self._send_lock:
            if not self.closing and self.state is State.PLAY:
                for frame in frames:
                    self.writer.write(frame)
                await asyncio.wait_for(self.writer.drain(), self.cfg.write_timeout)

    async def _send_current(self, make_packet) -> None:
        """Evaluate an optional synchronous packet factory in actual write order."""
        async with asyncio.timeout(self.cfg.write_timeout), self._send_lock:
            if not self.closing and (packet := make_packet()) is not None:
                await self._write_frame(self._frame_for(packet))

    async def _send_current_packets(self, make_packets) -> None:
        """Write a current group of dependent packets in order under one lock."""
        async with asyncio.timeout(self.cfg.write_timeout), self._send_lock:
            if not self.closing and (packets := make_packets()):
                frames = tuple(map(self._frame_for, packets))
                for frame in frames:
                    self.writer.write(frame)
                await self.writer.drain()

    def _write_frame(self, frame):
        self.writer.write(frame)
        return asyncio.wait_for(self.writer.drain(), self.cfg.write_timeout)

    def _frame_for(self, packet):
        if packet.STATE is not self.state:
            raise RuntimeError(
                f"{type(packet).__name__} paketi {packet.STATE.name} durumuna ait ama bağlantı {self.state.name} durumunda"
            )
        cache_key = packet.cache_key()
        key = (self.compression_threshold, self.cfg.compression_level, cache_key) if cache_key is not None else None
        cached = self.server.frame_cache.get(key) if key is not None else None
        raw = None
        if cached is None:
            raw = self._encode_packet(packet)
            if self.compression_threshold >= 0:
                if len(raw) >= self.compression_threshold:
                    body = encode_varint(len(raw)) + zlib.compress(raw, self.cfg.compression_level)
                else:
                    body = b"\x00" + raw
            else:
                body = raw
            frame = encode_varint(len(body)) + body
            if key is not None:
                # Charge input payload too: keys may retain section/light buffers.
                self.server.frame_cache.put(key, frame, len(raw) + len(frame))
        else:
            frame = cached
        if self.log.isEnabledFor(TRACE) and raw is None:
            raw = self._encode_packet(packet)
        self._log_packet(Direction.CLIENTBOUND, packet.ID, packet, raw or b"")
        self.packets_out += 1
        self.bytes_out += len(frame)
        return frame

    @staticmethod
    def _encode_packet(packet):
        w = PacketWriter().write_varint(packet.ID)
        packet.write(w)
        return w.getvalue()

    def _log_packet(self, direction: Direction, packet_id: int, packet: Packet, raw: bytes) -> None:
        level = packet.LOG_LEVEL
        if self.log.isEnabledFor(level):
            self.log.log(level, "%s 0x%02X %s", direction.arrow, packet_id, packet.describe())
        if self.log.isEnabledFor(TRACE):
            self.log.log(TRACE, "%s ham (%d bayt, id dahil):\n%s", direction.arrow, len(raw), hexdump(raw, 64))
