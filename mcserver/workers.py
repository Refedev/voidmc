"""Lazy multi-core worker pools for chunk gen/lighting, network compression, and physics.

Uses Python 3.15+ stdlib `InterpreterPoolExecutor` (per-interpreter GIL, true
multi-core CPU parallelism inside one process) for chunk generation & lighting,
and dedicated `ThreadPoolExecutor` pools for GIL-releasing `zlib` packet
compression (`network`) and off-loop collision stepping (`physics`).

Zero threads or subinterpreters are spawned until the first request arrives.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import concurrent.futures
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import zlib

from .protocol.buffer import PacketWriter, encode_varint

_HAS_INTERP_POOL = hasattr(concurrent.futures, "InterpreterPoolExecutor")

# Thread pools share modules, so their mutable caches must remain thread-local.
_worker_state = threading.local()


def _init_chunk_interpreter() -> None:
    # InterpreterPoolExecutor runs one job at a time per isolated interpreter.
    # Its thread-local state may be reset between calls, unlike module globals.
    global _worker_state
    _worker_state = SimpleNamespace()


def _is_gil_enabled() -> bool:
    fn = getattr(sys, "_is_gil_enabled", None)
    if fn is None:
        return True
    try:
        return bool(fn())
    except Exception:
        return True


@lru_cache(maxsize=4)
def _registry(data_dir):
    from .registry import RegistryManager
    return RegistryManager(Path(data_dir))


@lru_cache(maxsize=16)
def _encoder(enc_spec_or_dir, dimension, biome):
    from .world.encoding import ChunkEncoder
    if isinstance(enc_spec_or_dir, tuple):
        # A dimension name alone cannot distinguish custom heights or biome IDs.
        return ChunkEncoder.from_spec(enc_spec_or_dir)
    return ChunkEncoder(_registry(enc_spec_or_dir), dimension, biome)


def _interp_context(spec: tuple):
    """Return (encoder, generator) cached for the current worker thread/interpreter."""
    kind, enc_spec_or_dir, dimension, biome, *params = spec
    encoder = _encoder(enc_spec_or_dir, dimension, biome)
    generators = getattr(_worker_state, "generators", None)
    if generators is None:
        generators = _worker_state.generators = {}
    generator = generators.get(spec)
    if generator is None:
        if kind == "landscape":
            from .world.landscape import LandscapeGenerator
            seed, sea_level, caves, surface_details, structures = params
            generator = LandscapeGenerator(
                seed,
                sea_level,
                caves=caves,
                surface_details=surface_details,
                structures=structures,
                sample_cache_bytes=512 * 1024,
                sample_cache_entries=1024,
            )
        elif kind == "nether":
            from .world.nether import NetherGenerator
            seed, structures = params
            generator = NetherGenerator(
                seed,
                structures=structures,
                sample_cache_bytes=512 * 1024,
                sample_cache_entries=512,
            )
        elif kind == "end":
            from .world.end import EndGenerator
            seed, bedrock_caps = params
            generator = EndGenerator(seed, bedrock_caps=bedrock_caps)
        elif kind == "platform":
            from .world.generator import PlatformGenerator
            radius, y, state = params
            generator = PlatformGenerator(radius=radius, y=y, state=state)
        elif kind == "empty":
            from .world.generator import EmptyGenerator
            generator = EmptyGenerator()
        else:
            raise ValueError(f"unsupported worker generator kind: {kind!r}")
        if len(generators) >= 16:
            generators.clear()
        generators[spec] = generator
    return encoder, generator


def _interp_light(max_cells: int):
    engine = getattr(_worker_state, "engine", None)
    if engine is None or engine.max_cells != max_cells:
        from .world.light_data import light_data
        from .world.lighting import LightEngine
        engine = _worker_state.engine = LightEngine(light_data(), max_cells=max_cells)
    prep_cache = getattr(_worker_state, "prepared", None)
    if prep_cache is None:
        from .cache import ByteCache
        prep_cache = _worker_state.prepared = ByteCache(3 * 1024 * 1024, 96)
    return engine.data, engine, prep_cache


def _build_edit_group(spec, coords):
    """Return private native chunks, including the per-block fluid flags."""
    encoder, generator = _interp_context(spec)
    return tuple(((x, z), generator.generate(x, z, encoder)) for x, z in coords)


def _build_raw_group(spec: tuple, coords: tuple[tuple[int, int], ...]) -> tuple:
    """Generate and encode untouched chunks inside a worker interpreter."""
    from .world.blocks import ChunkBlocks
    encoder, generator = _interp_context(spec)
    out = []
    empty = encoder.empty_data
    for cx, cz in coords:
        blocks = generator.generate(cx, cz, encoder)
        if blocks is None:
            sections = empty
        elif isinstance(blocks, ChunkBlocks):
            sections = encoder.encode_chunk(blocks)
        else:
            sections = blocks
        out.append((cx, cz, sections))
    return tuple(out)


def _prepare_neighbor(encoder, generator, data, x, z):
    from .world.blocks import ChunkBlocks
    from .world.lighting import prepare_chunk_sync

    raw = generator.generate(x, z, encoder)
    if isinstance(raw, ChunkBlocks):
        native = raw
    elif raw is None or raw == encoder.empty_data:
        native = ChunkBlocks(encoder.min_y, encoder.height)
    else:
        native = encoder.decode_chunk(raw)
    return prepare_chunk_sync(native, encoder, data)


def _prepare_group(spec, coords, max_cells):
    encoder, generator = _interp_context(spec)
    data = _interp_light(max_cells)[0]
    return tuple((x, z, _prepare_neighbor(encoder, generator, data, x, z)) for x, z in coords)


def halo_coords(cx, cz):
    for z in range(cz - 1, cz + 2):
        for x in range(cx - 1, cx + 2):
            yield x, z


@dataclass(frozen=True, slots=True)
class _LightInput:
    properties: tuple
    patterns: tuple
    emission_sections: int


def _solve_shared_group(spec, coords, max_cells, inputs):
    encoder, _ = _interp_context(spec)
    engine = _interp_light(max_cells)[1]
    return tuple(engine.solve_light_sync([inputs[pos] for pos in halo_coords(*center)], encoder)
                 for center in coords)


def _build_lit_group(spec, coords, max_cells, prepared=None):
    """Use shared immutable snapshots when supplied, otherwise a worker-local LRU."""
    encoder, generator = _interp_context(spec)
    data, engine, prep_cache = _interp_light(max_cells)
    out = []
    for cx, cz in coords:
        if prepared is not None:
            halo = [prepared[pos] for pos in halo_coords(cx, cz)]
        else:
            halo = []
            for x, z in halo_coords(cx, cz):
                key = (spec, x, z)
                entry = prep_cache.get(key)
                if entry is None:
                    entry = _prepare_neighbor(encoder, generator, data, x, z)
                    prep_cache.put(key, entry, entry.byte_size)
                halo.append(entry)
        lit = engine.solve_sync(halo, encoder)
        out.append((cx, cz, lit.section_data, lit.light_data, lit.heightmaps))
    return tuple(out)


def _encode_and_compress_packet(packet, threshold: int, level: int) -> tuple[bytes, int]:
    """Encode a single clientbound packet and run GIL-releasing zlib compression."""
    w = PacketWriter().write_varint(packet.ID)
    packet.write(w)
    raw = w.getvalue()
    raw_len = len(raw)
    if threshold >= 0:
        if raw_len >= threshold:
            body = encode_varint(raw_len) + zlib.compress(raw, level)
        else:
            body = b"\x00" + raw
    else:
        body = raw
    return encode_varint(len(body)) + body, raw_len


def _encode_and_compress_batch(items: list, threshold: int, level: int) -> list[tuple[bytes, int]]:
    return [_encode_and_compress_packet(pkt, threshold, level) for pkt in items]


def generator_spec(instance) -> tuple | None:
    """Build a primitive immutable spec for built-in deterministic generators.

    Returns ``None`` for custom application generators, signaling safe fallback
    to the event-loop builder.
    """
    from .world.end import EndGenerator
    from .world.generator import EmptyGenerator, PlatformGenerator
    from .world.landscape import LandscapeGenerator
    from .world.nether import NetherGenerator

    gen = instance.generator
    enc = instance.encoder
    enc_spec = enc.to_spec() if hasattr(enc, "to_spec") else str(instance.server.cfg.data_dir)
    biome = getattr(enc, "_biome_name", None)
    if biome is None:
        target = enc.biome_id
        for name, idx in enc.biome_ids.items():
            if idx == target:
                biome = name
                break
        else:
            biome = "minecraft:plains"
    gtype = type(gen)
    if gtype is LandscapeGenerator:
        return (
            "landscape",
            enc_spec,
            enc.dimension,
            biome,
            int(gen.seed),
            int(gen.sea_level),
            bool(gen.caves),
            bool(gen.surface_details),
            bool(gen.structures),
        )
    if gtype is NetherGenerator:
        return ("nether", enc_spec, enc.dimension, biome, int(gen.seed), bool(gen.structures))
    if gtype is EndGenerator:
        return ("end", enc_spec, enc.dimension, biome, int(gen.seed), gen.bedrock_caps)
    if gtype is PlatformGenerator:
        return ("platform", enc_spec, enc.dimension, biome, int(gen.radius), int(gen.y), int(gen.state))
    if gtype is EmptyGenerator:
        return ("empty", enc_spec, enc.dimension, biome)
    return None


def group_chunk_coords(
    coords: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    workers: int,
    *,
    max_group: int = 4,
) -> list[tuple[tuple[int, int], ...]]:
    """Group coords into spatially coherent 2x2 tiles for halo cache reuse.

    When total chunk count is small relative to ``workers``, splits into smaller
    groups so every CPU core stays busy.
    """
    n = len(coords)
    if n == 0:
        return []
    if workers <= 1 or n == 1:
        return [tuple(coords)]
    target_group = max(1, min(max_group, (n + workers - 1) // workers))
    if target_group == 1:
        return [(c,) for c in coords]
    # Bucket into 2x2 tiles preserving insertion order (near-to-far from player).
    buckets: OrderedDict[tuple[int, int], list[tuple[int, int]]] = OrderedDict()
    for cx, cz in coords:
        tile = (cx >> 1, cz >> 1)
        bucket = buckets.get(tile)
        if bucket is None:
            buckets[tile] = [(cx, cz)]
        else:
            bucket.append((cx, cz))
    groups: list[tuple[tuple[int, int], ...]] = []
    cur: list[tuple[int, int]] = []
    for tile_coords in buckets.values():
        if len(tile_coords) >= target_group:
            for i in range(0, len(tile_coords), target_group):
                groups.append(tuple(tile_coords[i:i + target_group]))
            continue
        if cur and len(cur) + len(tile_coords) > target_group:
            groups.append(tuple(cur))
            cur = []
        cur.extend(tile_coords)
        if len(cur) >= target_group:
            groups.append(tuple(cur))
            cur = []
    if cur:
        groups.append(tuple(cur))
    return groups


@dataclass(frozen=True, slots=True)
class WorkerLayout:
    """Resolved CPU worker allocation across subsystems."""
    cpu_count: int
    cores: int
    chunk_workers: int
    network_workers: int
    physics_workers: int
    chunk_backend: str


def resolve_worker_layout(cfg) -> WorkerLayout:
    """Compute effective worker counts from ``ServerConfig``."""
    cpu_count = os.cpu_count() or 1
    cores = cpu_count if cfg.worker_cores == 0 else cfg.worker_cores

    # Single-core mode takes precedence over the preset's pool sizes.
    if cores == 1:
        return WorkerLayout(cpu_count, cores, 0, 0, 0, "inline")
    if cores <= 3:
        auto_net = 1
        auto_phys = 1
        auto_chunk = 1
    else:
        auto_net = 1 if cores < 8 else min(4, cores // 4)
        auto_phys = 1 if cores < 12 else min(4, cores // 6)
        auto_chunk = max(1, cores - auto_net - auto_phys)

    chunk_w = auto_chunk if cfg.chunk_workers == 0 else cfg.chunk_workers
    net_w = auto_net if cfg.network_workers == 0 else cfg.network_workers
    phys_w = auto_phys if cfg.physics_workers == 0 else cfg.physics_workers

    if chunk_w <= 0:
        backend = "inline"
    elif not _is_gil_enabled():
        backend = "threads-nogil"
    elif _HAS_INTERP_POOL:
        backend = "subinterpreters"
        if cfg.chunk_workers == 0:
            chunk_w = min(4, chunk_w)
    else:
        backend = "threads"

    return WorkerLayout(
        cpu_count=cpu_count,
        cores=cores,
        chunk_workers=chunk_w,
        network_workers=net_w,
        physics_workers=phys_w,
        chunk_backend=backend,
    )


class ServerWorkers:
    """Owns dedicated lazy pools for chunk gen/lighting, network compression, and physics."""

    __slots__ = (
        "layout",
        "_chunk_pool",
        "_network_pool",
        "_physics_pool",
        "_closed",
        "chunks_offloaded",
        "frames_offloaded",
        "physics_offloaded",
    )

    def __init__(self, cfg) -> None:
        self.layout = resolve_worker_layout(cfg)
        self._chunk_pool: concurrent.futures.Executor | None = None
        self._network_pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._physics_pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._closed = False
        self.chunks_offloaded = 0
        self.frames_offloaded = 0
        self.physics_offloaded = 0

    @property
    def chunk_enabled(self) -> bool:
        return not self._closed and self.layout.chunk_workers > 0

    @property
    def network_enabled(self) -> bool:
        return not self._closed and self.layout.network_workers > 0

    @property
    def physics_enabled(self) -> bool:
        return not self._closed and self.layout.physics_workers > 0

    @property
    def active_pools(self) -> dict[str, bool]:
        return {
            "chunks": self._chunk_pool is not None,
            "network": self._network_pool is not None,
            "physics": self._physics_pool is not None,
        }

    def _get_chunk_pool(self) -> concurrent.futures.Executor:
        if self._closed:
            raise RuntimeError("server workers are closed")
        pool = self._chunk_pool
        if pool is None:
            w = self.layout.chunk_workers
            if self.layout.chunk_backend == "subinterpreters":
                pool = concurrent.futures.InterpreterPoolExecutor(
                    max_workers=w, initializer=_init_chunk_interpreter,
                )
            else:
                pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=w, thread_name_prefix="voidmc-chunk"
                )
            self._chunk_pool = pool
        return pool

    def _get_network_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        if self._closed:
            raise RuntimeError("server workers are closed")
        pool = self._network_pool
        if pool is None:
            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=self.layout.network_workers,
                thread_name_prefix="voidmc-net",
            )
            self._network_pool = pool
        return pool

    def _get_physics_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        if self._closed:
            raise RuntimeError("server workers are closed")
        pool = self._physics_pool
        if pool is None:
            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=self.layout.physics_workers,
                thread_name_prefix="voidmc-phys",
            )
            self._physics_pool = pool
        return pool

    async def build_raw_chunks(self, spec: tuple, coords: list[tuple[int, int]]) -> list[tuple[int, int, bytes]]:
        if not coords:
            return []
        if self.layout.chunk_backend == "inline" and not self._closed:
            return list(_build_raw_group(spec, tuple(coords)))
        pool = self._get_chunk_pool()
        loop = asyncio.get_running_loop()
        groups = group_chunk_coords(coords, self.layout.chunk_workers, max_group=4)
        tasks = [loop.run_in_executor(pool, _build_raw_group, spec, grp) for grp in groups]
        results = await asyncio.gather(*tasks)
        merged: list[tuple[int, int, bytes]] = []
        for group_res in results:
            merged.extend(group_res)
        self.chunks_offloaded += len(merged)
        return merged

    async def build_edit_chunks(self, spec, coords):
        """Prepare a bounded edit spanning at most four neighboring chunks."""
        if not coords:
            return {}
        if len(coords) > 4 or spec[0] not in ('landscape', 'nether', 'end'):
            raise ValueError('expected at most four native terrain chunks')
        if self.layout.chunk_backend == 'inline' and not self._closed:
            return dict(_build_edit_group(spec, coords))
        pool = self._get_chunk_pool()
        loop = asyncio.get_running_loop()
        groups = group_chunk_coords(coords, self.layout.chunk_workers, max_group=4)
        results = await asyncio.gather(*(loop.run_in_executor(pool, _build_edit_group, spec, group)
                                         for group in groups))
        self.chunks_offloaded += len(coords)
        return dict(pair for group in results for pair in group)

    async def prepare_neighbors(self, spec, coords, max_cells):
        """Prepare each missing neighbor once across the batch, on existing workers."""
        pool = self._get_chunk_pool()
        loop = asyncio.get_running_loop()
        groups = group_chunk_coords(coords, self.layout.chunk_workers)
        return await asyncio.gather(*(loop.run_in_executor(pool, _prepare_group, spec, group, max_cells)
                                      for group in groups))

    async def build_lit_chunks(
        self,
        spec: tuple,
        coords: list[tuple[int, int]],
        *,
        max_cells: int = 2_000_000,
        prepared=None,
    ) -> list[tuple[int, int, bytes, bytes, bytes]]:
        if not coords:
            return []
        if self.layout.chunk_backend == "inline" and not self._closed:
            return list(_build_lit_group(spec, tuple(coords), max_cells, prepared))
        pool = self._get_chunk_pool()
        loop = asyncio.get_running_loop()
        groups = group_chunk_coords(coords, self.layout.chunk_workers, max_group=4)
        if prepared is not None and self.layout.chunk_backend == "subinterpreters":
            # Keep immutable section payloads and heightmaps in their owning
            # interpreter. Only light inputs cross the boundary, once per group.
            inputs = {pos: _LightInput(p.properties, p.patterns, p.emission_sections)
                      for pos, p in prepared.items()}
            tasks = []
            for group in groups:
                subset = {pos: inputs[pos] for center in group for pos in halo_coords(*center)}
                tasks.append(loop.run_in_executor(pool, _solve_shared_group, spec, group, max_cells, subset))
            results = await asyncio.gather(*tasks)
            merged = []
            for group, lights in zip(groups, results, strict=True):
                for (x, z), light in zip(group, lights, strict=True):
                    center = prepared[x, z]
                    merged.append((x, z, center.section_data, light, center.heightmaps))
            self.chunks_offloaded += len(merged)
            return merged
        tasks = []
        for group in groups:
            tasks.append(loop.run_in_executor(pool, _build_lit_group, spec, group, max_cells, prepared))
        results = await asyncio.gather(*tasks)
        merged: list[tuple[int, int, bytes, bytes, bytes]] = []
        for group_res in results:
            merged.extend(group_res)
        self.chunks_offloaded += len(merged)
        return merged

    async def encode_frames(
        self, packets: list, threshold: int, level: int
    ) -> list[tuple[bytes, int]]:
        """Encode and zlib-compress packets in parallel on network worker threads."""
        n = len(packets)
        if n == 0:
            return []
        if not self.network_enabled or n == 1:
            return [_encode_and_compress_packet(p, threshold, level) for p in packets]
        pool = self._get_network_pool()
        loop = asyncio.get_running_loop()
        workers = self.layout.network_workers
        if workers <= 1 or n <= 2:
            res = await loop.run_in_executor(pool, _encode_and_compress_batch, packets, threshold, level)
            self.frames_offloaded += n
            return res
        step = max(1, (n + workers - 1) // workers)
        slices = [packets[i:i + step] for i in range(0, n, step)]
        parts = await asyncio.gather(
            *(loop.run_in_executor(pool, _encode_and_compress_batch, sl, threshold, level) for sl in slices)
        )
        merged: list[tuple[bytes, int]] = []
        for part in parts:
            merged.extend(part)
        self.frames_offloaded += n
        return merged

    async def run_physics(self, fn, *args):
        """Run a pure/snapshot-isolated physics step on the dedicated physics thread pool."""
        if not self.physics_enabled:
            return fn(*args)
        pool = self._get_physics_pool()
        loop = asyncio.get_running_loop()
        self.physics_offloaded += 1
        return await loop.run_in_executor(pool, fn, *args)

    def close(self) -> None:
        self._closed = True
        for attr in ("_chunk_pool", "_network_pool", "_physics_pool"):
            pool = getattr(self, attr)
            if pool is not None:
                setattr(self, attr, None)
                try:
                    pool.shutdown(wait=True, cancel_futures=True)
                except Exception:
                    pass

    async def aclose(self) -> None:
        self._closed = True
        pools = []
        for attr in ("_chunk_pool", "_network_pool", "_physics_pool"):
            pool = getattr(self, attr)
            if pool is not None:
                setattr(self, attr, None)
                pools.append(pool)
        if not pools:
            return
        for pool in pools:
            try:
                await asyncio.to_thread(pool.shutdown, wait=True, cancel_futures=True)
            except Exception:
                pass
