"""Minecraft ağ protokolünün ilkel veri tipleri: VarInt, string, UUID, sayılar ..."""
from __future__ import annotations

import struct
import uuid as uuid_lib


class ProtocolError(Exception):
    """Geçersiz / bozuk veri alındı."""


class PacketReader:
    """Bir paketin gövdesini (id'den sonrası) okur."""

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.data = data
        self.pos = pos

    # -- yardımcılar
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def read_bytes(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ProtocolError(f"Buffer yetersiz: {n} bayt isteniyor, {self.remaining()} kaldı")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def read_rest(self) -> bytes:
        return self.read_bytes(self.remaining())

    def _unpack(self, fmt: str, size: int):
        return struct.unpack(fmt, self.read_bytes(size))[0]

    # -- sayılar (hepsi big-endian)
    def read_ubyte(self) -> int:
        return self._unpack(">B", 1)

    def read_byte(self) -> int:
        return self._unpack(">b", 1)

    def read_bool(self) -> bool:
        return self.read_ubyte() != 0

    def read_ushort(self) -> int:
        return self._unpack(">H", 2)

    def read_short(self) -> int:
        return self._unpack(">h", 2)

    def read_int(self) -> int:
        return self._unpack(">i", 4)

    def read_long(self) -> int:
        return self._unpack(">q", 8)

    def read_float(self) -> float:
        return self._unpack(">f", 4)

    def read_double(self) -> float:
        return self._unpack(">d", 8)

    # -- VarInt / VarLong
    def read_varint(self) -> int:
        result = 0
        for i in range(5):
            b = self.read_ubyte()
            result |= (b & 0x7F) << (7 * i)
            if not b & 0x80:
                return result - (1 << 32) if result & (1 << 31) else result
        raise ProtocolError("VarInt 5 bayttan uzun")

    def read_varlong(self) -> int:
        result = 0
        for i in range(10):
            b = self.read_ubyte()
            result |= (b & 0x7F) << (7 * i)
            if not b & 0x80:
                return result - (1 << 64) if result & (1 << 63) else result
        raise ProtocolError("VarLong 10 bayttan uzun")

    # -- diğer tipler
    def read_string(self, max_chars: int = 32767) -> str:
        length = self.read_varint()
        if length < 0 or length > max_chars * 3:
            raise ProtocolError(f"String uzunluğu geçersiz: {length}")
        raw = self.read_bytes(length)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError(f"String UTF-8 değil: {exc}") from exc
        if len(text) > max_chars:
            raise ProtocolError(f"String çok uzun: {len(text)} > {max_chars}")
        return text

    def read_uuid(self) -> uuid_lib.UUID:
        return uuid_lib.UUID(bytes=self.read_bytes(16))

    def read_byte_array(self) -> bytes:
        return self.read_bytes(self.read_varint())


class PacketWriter:
    """Bir paketin gövdesini oluşturur."""

    __slots__ = ("buf",)

    def __init__(self) -> None:
        self.buf = bytearray()

    def getvalue(self) -> bytes:
        return bytes(self.buf)

    def __len__(self) -> int:
        return len(self.buf)

    def write_bytes(self, data: bytes) -> "PacketWriter":
        self.buf += data
        return self

    def write_ubyte(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">B", v)
        return self

    def write_byte(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">b", v)
        return self

    def write_bool(self, v: bool) -> "PacketWriter":
        self.buf.append(1 if v else 0)
        return self

    def write_ushort(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">H", v)
        return self

    def write_short(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">h", v)
        return self

    def write_int(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">i", v)
        return self

    def write_uint(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">I", v)
        return self

    def write_long(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">q", v)
        return self

    def write_ulong(self, v: int) -> "PacketWriter":
        self.buf += struct.pack(">Q", v)
        return self

    def write_float(self, v: float) -> "PacketWriter":
        self.buf += struct.pack(">f", v)
        return self

    def write_double(self, v: float) -> "PacketWriter":
        self.buf += struct.pack(">d", v)
        return self

    def write_varint(self, v: int) -> "PacketWriter":
        v &= 0xFFFFFFFF
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                self.buf.append(b | 0x80)
            else:
                self.buf.append(b)
                return self

    def write_varlong(self, v: int) -> "PacketWriter":
        v &= 0xFFFFFFFFFFFFFFFF
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                self.buf.append(b | 0x80)
            else:
                self.buf.append(b)
                return self

    def write_string(self, s: str) -> "PacketWriter":
        raw = s.encode("utf-8")
        self.write_varint(len(raw))
        self.buf += raw
        return self

    def write_uuid(self, u: uuid_lib.UUID) -> "PacketWriter":
        self.buf += u.bytes
        return self

    def write_byte_array(self, data: bytes) -> "PacketWriter":
        self.write_varint(len(data))
        self.buf += data
        return self


def encode_varint(v: int) -> bytes:
    return PacketWriter().write_varint(v).getvalue()
