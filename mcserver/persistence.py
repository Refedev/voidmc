"""Lossless codecs and atomic directory storage for VoidMC disk persistence."""
from __future__ import annotations

from array import array
import json
import os
from pathlib import Path
import struct
import zlib

from .protocol.packets.gameplay import ItemStack
from .world.biomes import BiomeSection
from .world.blocks import BlockSection, ChunkBlocks, validate_state

_CHUNK_MAGIC = b"VCHK\x01"
_CHUNK_HEADER = struct.Struct("<iiHBH")
_SECTION_HEADER = struct.Struct("<HBH")
_BIOME_HEADER = struct.Struct("<HB")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes to disk using a sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, payload: object) -> None:
    """Atomically write compact UTF-8 JSON to disk."""
    encoded = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    atomic_write_bytes(path, encoded)


def read_json(path: Path) -> object | None:
    """Read UTF-8 JSON from disk, returning None if the file does not exist."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    return json.loads(raw.decode("utf-8"))


def _encode_biome_section(value) -> bytes:
    if isinstance(value, bytes):
        value = BiomeSection.decode(value)
    palette = value.palette
    indices = value.indices
    out = bytearray(_BIOME_HEADER.pack(len(palette), 1 if indices is not None else 0))
    if palette:
        out += struct.pack(f"<{len(palette)}H", *palette)
    if indices is not None:
        if len(indices) != 64:
            raise ValueError("biome section indices must be 64 bytes")
        out += indices
    return bytes(out)


def _decode_biome_section(view: memoryview, offset: int) -> tuple[BiomeSection, int]:
    if offset + _BIOME_HEADER.size > len(view):
        raise ValueError("truncated biome section header")
    pal_len, has_indices = _BIOME_HEADER.unpack_from(view, offset)
    offset += _BIOME_HEADER.size
    if pal_len < 1 or offset + pal_len * 2 > len(view):
        raise ValueError("invalid biome palette")
    palette = struct.unpack_from(f"<{pal_len}H", view, offset)
    offset += pal_len * 2
    if not has_indices:
        if pal_len != 1:
            raise ValueError("uniform biome section must have palette length 1")
        return BiomeSection(palette[0]), offset
    if offset + 64 > len(view):
        raise ValueError("truncated biome indices")
    indices = bytes(view[offset:offset + 64])
    offset += 64
    try:
        cells = [palette[idx] for idx in indices]
    except IndexError as exc:
        raise ValueError("biome index out of palette range") from exc
    return BiomeSection(cells), offset


def encode_chunk_blocks(chunk: ChunkBlocks) -> bytes:
    """Losslessly serialize a ChunkBlocks instance (sections, fluids, biomes)."""
    if not isinstance(chunk, ChunkBlocks):
        raise TypeError("expected ChunkBlocks")
    sections = sorted(chunk._sections.items())
    biomes = sorted(chunk._biomes.items())
    out = bytearray(_CHUNK_HEADER.pack(
        chunk.min_y,
        chunk.height,
        len(sections),
        1 if chunk.biomes is not None else 0,
        len(biomes),
    ))
    for si, section in sections:
        pal_len = len(section.palette)
        out += _SECTION_HEADER.pack(si, section.bits, pal_len)
        out += struct.pack(f"<{pal_len}I", *section.palette)
        out += struct.pack(f"<{pal_len}H", *section.counts)
        out += struct.pack("<I", len(section.data))
        out += section.data
    if chunk.biomes is not None:
        out += _encode_biome_section(chunk.biomes)
    for si, bio in biomes:
        out += struct.pack("<H", si)
        out += _encode_biome_section(bio)
    return _CHUNK_MAGIC + zlib.compress(bytes(out), level=1)


def decode_chunk_blocks(raw: bytes) -> ChunkBlocks:
    """Deserialize a ChunkBlocks payload produced by encode_chunk_blocks."""
    if not isinstance(raw, (bytes, bytearray)) or not raw.startswith(_CHUNK_MAGIC):
        raise ValueError("invalid chunk magic header")
    try:
        body = zlib.decompress(raw[len(_CHUNK_MAGIC):])
    except zlib.error as exc:
        raise ValueError(f"corrupt chunk payload: {exc}") from exc
    view = memoryview(body)
    if len(view) < _CHUNK_HEADER.size:
        raise ValueError("truncated chunk header")
    min_y, height, sec_count, has_default_biome, bio_count = _CHUNK_HEADER.unpack_from(view, 0)
    offset = _CHUNK_HEADER.size
    chunk = ChunkBlocks(min_y, height)
    max_sections = height // 16

    for _ in range(sec_count):
        if offset + _SECTION_HEADER.size > len(view):
            raise ValueError("truncated section header")
        si, bits, pal_len = _SECTION_HEADER.unpack_from(view, offset)
        offset += _SECTION_HEADER.size
        if si >= max_sections or bits not in (0, 1, 2, 4, 8, 16) or pal_len < 1:
            raise ValueError("invalid section metadata")
        pal_bytes = pal_len * 4
        cnt_bytes = pal_len * 2
        if offset + pal_bytes + cnt_bytes + 4 > len(view):
            raise ValueError("truncated section palette/counts")
        palette = struct.unpack_from(f"<{pal_len}I", view, offset)
        offset += pal_bytes
        counts = struct.unpack_from(f"<{pal_len}H", view, offset)
        offset += cnt_bytes
        for packed_state in palette:
            validate_state(packed_state >> 1, bool(packed_state & 1))
        if sum(counts) != 4096:
            raise ValueError("corrupt section block counts")
        (data_len,) = struct.unpack_from("<I", view, offset)
        offset += 4
        expected_len = 0 if bits == 0 else (4096 * bits) // 8
        if data_len != expected_len or offset + data_len > len(view):
            raise ValueError("invalid section block data length")
        section = BlockSection()
        section.palette = array("I", palette)
        section.counts = array("H", counts)
        section.bits = bits
        section.data = bytearray(view[offset:offset + data_len])
        offset += data_len
        chunk._sections[si] = section

    if has_default_biome:
        chunk.biomes, offset = _decode_biome_section(view, offset)
    for _ in range(bio_count):
        if offset + 2 > len(view):
            raise ValueError("truncated biome section index")
        (si,) = struct.unpack_from("<H", view, offset)
        offset += 2
        if si >= max_sections:
            raise ValueError("biome section index out of range")
        bio, offset = _decode_biome_section(view, offset)
        chunk._biomes[si] = bio
    if offset != len(view):
        raise ValueError("trailing bytes in chunk payload")
    return chunk


def encode_item_stack(item: ItemStack | None) -> dict | None:
    """Serialize an ItemStack (including components) to a JSON-safe dict."""
    if item is None:
        return None
    out: dict = {"id": int(item.item_id), "count": int(item.count)}
    if item.components:
        out["c"] = [[int(kind), payload.hex()] for kind, payload in item.components]
    return out


def decode_item_stack(raw: dict | None, *, data=None) -> ItemStack | None:
    """Deserialize an ItemStack from JSON, optionally validating against game_data()."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None
    components = tuple((int(kind), bytes.fromhex(body)) for kind, body in raw.get("c", ()))
    stack = ItemStack(int(raw["id"]), int(raw["count"]), components)
    if data is not None and not data.valid_item(stack):
        return None
    return stack


def _safe_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in name)


class DirectoryStorage:
    """Simple atomic file-based backend for worlds, chunks, block entities, and players."""

    FORMAT_VERSION = 1

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def ensure_root(self) -> None:
        meta_path = self.root / "meta.json"
        if not meta_path.exists():
            atomic_write_json(meta_path, {"format": self.FORMAT_VERSION})

    def _world_dir(self, world_name: str) -> Path:
        return self.root / "worlds" / _safe_name(world_name)

    def save_chunk(self, world_name: str, cx: int, cz: int, payload: bytes) -> None:
        self.ensure_root()
        atomic_write_bytes(self._world_dir(world_name) / "chunks" / f"{cx}_{cz}.vchunk", payload)

    def load_chunks(self, world_name: str) -> list[tuple[int, int, bytes]]:
        chunks_dir = self._world_dir(world_name) / "chunks"
        if not chunks_dir.is_dir():
            return []
        loaded: list[tuple[int, int, bytes]] = []
        for file_path in sorted(chunks_dir.glob("*.vchunk")):
            stem = file_path.stem
            cx_str, sep, cz_str = stem.partition("_")
            if not sep:
                continue
            try:
                cx, cz = int(cx_str), int(cz_str)
            except ValueError:
                continue
            loaded.append((cx, cz, file_path.read_bytes()))
        return loaded

    def save_world_meta(self, world_name: str, payload: dict) -> None:
        self.ensure_root()
        atomic_write_json(self._world_dir(world_name) / "meta.json", payload)

    def load_world_meta(self, world_name: str) -> dict | None:
        data = read_json(self._world_dir(world_name) / "meta.json")
        return data if isinstance(data, dict) else None

    def save_block_entities(self, world_name: str, payload: dict) -> None:
        self.ensure_root()
        atomic_write_json(self._world_dir(world_name) / "block_entities.json", payload)

    def load_block_entities(self, world_name: str) -> dict | None:
        data = read_json(self._world_dir(world_name) / "block_entities.json")
        return data if isinstance(data, dict) else None

    def save_player(self, player_uuid, payload: dict) -> None:
        self.ensure_root()
        atomic_write_json(self.root / "players" / f"{player_uuid}.json", payload)

    def load_player(self, player_uuid) -> dict | None:
        data = read_json(self.root / "players" / f"{player_uuid}.json")
        return data if isinstance(data, dict) else None
