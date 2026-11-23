"""
Ağ üzerinden gönderilen NBT (1.20.2+ : kök etiketin ADI YOKTUR).

NBT değerlerini "tipli düğümler" olarak tutuyoruz (PrismarineJS'in JSON biçimi):

    {"type": "compound", "value": {"ad": <düğüm>, ...}}
    {"type": "list",     "value": {"type": "string", "value": ["a", "b"]}}
    {"type": "int",      "value": 5}

Böylece resmi sunucudan alınan registry verisi bire bir kullanılabilir ve
int/float/double/byte ayrımı kaybolmaz.
"""
from __future__ import annotations

import struct
from typing import Any

TAG_END = 0
TAG_BYTE = 1
TAG_SHORT = 2
TAG_INT = 3
TAG_LONG = 4
TAG_FLOAT = 5
TAG_DOUBLE = 6
TAG_BYTE_ARRAY = 7
TAG_STRING = 8
TAG_LIST = 9
TAG_COMPOUND = 10
TAG_INT_ARRAY = 11
TAG_LONG_ARRAY = 12

_TYPE_IDS = {
    "end": TAG_END,
    "byte": TAG_BYTE,
    "short": TAG_SHORT,
    "int": TAG_INT,
    "long": TAG_LONG,
    "float": TAG_FLOAT,
    "double": TAG_DOUBLE,
    "byteArray": TAG_BYTE_ARRAY,
    "string": TAG_STRING,
    "list": TAG_LIST,
    "compound": TAG_COMPOUND,
    "intArray": TAG_INT_ARRAY,
    "longArray": TAG_LONG_ARRAY,
}

Node = dict  # {"type": str, "value": Any}


# ----------------------------------------------------------------------------- kurucu yardımcılar
def String(v: str) -> Node:
    return {"type": "string", "value": v}


def Byte(v: int) -> Node:
    return {"type": "byte", "value": v}


def Int(v: int) -> Node:
    return {"type": "int", "value": v}


def Float(v: float) -> Node:
    return {"type": "float", "value": v}


def Compound(d: dict[str, Node]) -> Node:
    return {"type": "compound", "value": d}


def text_component(text: str, color: str | None = None, bold: bool | None = None) -> Node:
    """Basit bir sohbet/metin bileşeni: {"text": ..., "color": ...} (NBT biçimi)."""
    d: dict[str, Node] = {"text": String(text)}
    if color:
        d["color"] = String(color)
    if bold is not None:
        d["bold"] = Byte(1 if bold else 0)
    return Compound(d)


def translated_component(key: str) -> Node:
    return Compound({'translate': String(key)})


# ----------------------------------------------------------------------------- kodlama
def mutf8(s: str) -> bytes:
    """Java 'Modified UTF-8': NUL -> C0 80, ek düzlem karakterleri vekil çift olarak (3+3 bayt)."""
    out = bytearray()
    for ch in s:
        cp = ord(ch)
        if cp == 0:
            out += b"\xC0\x80"
        elif cp < 0x80:
            out.append(cp)
        elif cp < 0x800:
            out += bytes((0xC0 | (cp >> 6), 0x80 | (cp & 0x3F)))
        elif cp < 0x10000:
            out += bytes((0xE0 | (cp >> 12), 0x80 | ((cp >> 6) & 0x3F), 0x80 | (cp & 0x3F)))
        else:
            cp -= 0x10000
            for surrogate in (0xD800 | (cp >> 10), 0xDC00 | (cp & 0x3FF)):
                out += bytes((0xE0 | (surrogate >> 12), 0x80 | ((surrogate >> 6) & 0x3F), 0x80 | (surrogate & 0x3F)))
    return bytes(out)


def _write_string_payload(out: bytearray, s: str) -> None:
    raw = mutf8(s)
    if len(raw) > 0xFFFF:
        raise ValueError("NBT string 65535 bayttan uzun")
    out += struct.pack(">H", len(raw))
    out += raw


def _write_payload(out: bytearray, type_name: str, value: Any) -> None:
    if type_name == "byte":
        out += struct.pack(">b", int(value))
    elif type_name == "short":
        out += struct.pack(">h", int(value))
    elif type_name == "int":
        out += struct.pack(">i", int(value))
    elif type_name == "long":
        if isinstance(value, (list, tuple)):  # prismarine: [yüksek32, düşük32]
            value = (int(value[0]) << 32) | (int(value[1]) & 0xFFFFFFFF)
            value = struct.unpack(">q", struct.pack(">Q", value & 0xFFFFFFFFFFFFFFFF))[0]
        out += struct.pack(">q", int(value))
    elif type_name == "float":
        out += struct.pack(">f", float(value))
    elif type_name == "double":
        out += struct.pack(">d", float(value))
    elif type_name == "string":
        _write_string_payload(out, value)
    elif type_name == "byteArray":
        out += struct.pack(">i", len(value))
        out += bytes(b & 0xFF for b in value)
    elif type_name == "intArray":
        out += struct.pack(">i", len(value))
        for v in value:
            out += struct.pack(">i", int(v))
    elif type_name == "longArray":
        out += struct.pack(">i", len(value))
        for v in value:
            out += struct.pack(">q", int(v))
    elif type_name == "list":
        elem_type = value["type"]
        items = value["value"]
        out.append(_TYPE_IDS[elem_type])
        out += struct.pack(">i", len(items))
        for item in items:
            if elem_type == "compound":
                _write_compound_body(out, item)  # liste içindeki compound'lar düğüm değil, ham sözlüktür
            else:
                _write_payload(out, elem_type, item)
    elif type_name == "compound":
        _write_compound_body(out, value)
    else:
        raise ValueError(f"Bilinmeyen NBT tipi: {type_name}")


def _write_compound_body(out: bytearray, entries: dict[str, Node]) -> None:
    for name, node in entries.items():
        out.append(_TYPE_IDS[node["type"]])
        _write_string_payload(out, name)
        _write_payload(out, node["type"], node["value"])
    out.append(TAG_END)


def encode_network_nbt(node: Node) -> bytes:
    """Kök etiketi (adsız) bayt dizisine çevirir: [tip] + [yük]."""
    out = bytearray()
    out.append(_TYPE_IDS[node["type"]])
    _write_payload(out, node["type"], node["value"])
    return bytes(out)
