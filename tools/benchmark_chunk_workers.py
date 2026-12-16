"""Profile the demo's lit worker path in a fresh process, without opening sockets."""
import argparse
import asyncio
import gc
from hashlib import sha256
from pathlib import Path
import sys
from time import perf_counter, process_time

if __name__ == '__main__' and not __package__:
    # Isolated interpreters inherit startup paths, not runtime sys.path edits.
    import subprocess
    raise SystemExit(subprocess.call(
        [sys.executable, '-B', '-m', 'tools.benchmark_chunk_workers', *sys.argv[1:]],
        cwd=Path(__file__).resolve().parents[1],
    ))

from mcserver import Server
from mcserver.__main__ import _resolve_app_config, install_vanilla_preset
from mcserver.world.chunk_tracker import ChunkTracker


def report_memory(stage):
    if sys.platform != 'win32':
        return
    import ctypes
    from ctypes import wintypes

    class ProcessMemory(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage',
                'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]

    counters = ProcessMemory()
    counters.cb = ctypes.sizeof(counters)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(
            wintypes.HANDLE(-1), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    print(f'{stage}: working set {counters.WorkingSetSize / 2**20:.1f} MiB, '
          f'peak {counters.PeakWorkingSetSize / 2**20:.1f} MiB, '
          f'private commit {counters.PrivateUsage / 2**20:.1f} MiB')


def report_caches(world):
    caches = [('terrain', world.cache)]
    if world.lighting is not None:
        caches.extend((('lighting', world.lighting.cache), ('prepared', world.lighting.prepared)))
    for name, cache in caches:
        if cache.bytes_used > cache.max_bytes or len(cache) > cache.max_entries:
            raise AssertionError(f'{name} cache exceeded its budget')
        print(f'  {name} {len(cache)}/{cache.max_entries} entries, '
              f'{cache.bytes_used / 2**20:.2f}/{cache.max_bytes / 2**20:g} MiB payload')


async def run(workers, areas, *, report_every=0, idle_seconds=2):
    cfg = _resolve_app_config(['--chunk-workers', str(workers), '--seed', '42'])
    server = Server(cfg.server)
    try:
        rt = install_vanilla_preset(server, world=cfg.world, gameplay=cfg.gameplay,
                                    permissions=cfg.permissions)
        await rt.prepare()
        print(sys.version, server.workers.layout)
        gc.collect()
        report_memory('ready')
        hashes = [sha256() for _ in range(3)]
        wall = cpu = 0.
        for j in range(areas):
            center = (16 * j, 0)
            coords = sorted(((x + center[0], z) for x in range(-4, 4) for z in range(-4, 4)),
                            key=lambda p: ChunkTracker.order_key(*p, center, 4))
            start, cpu_start = perf_counter(), process_time()
            pending = {}
            async with asyncio.TaskGroup() as tasks:
                for k in range(4):
                    for i in range(k, min(4, k + 3)):
                        if i not in pending:
                            batch = coords[16 * i:16 * (i + 1)]
                            pending[i] = tasks.create_task(rt.lobby.chunks_async(batch))
                    for packet in await pending.pop(k):
                        for digest, payload in zip(hashes, (packet.section_data, packet.light_data,
                                                           packet.heightmaps)):
                            digest.update(len(payload).to_bytes(4))
                            digest.update(payload)
            wall += perf_counter() - start
            cpu += process_time() - cpu_start
            if report_every and ((j + 1) % report_every == 0 or j + 1 == areas):
                report_memory(f'{(j + 1) * 64} chunks')
                report_caches(rt.lobby)
        print(f'{areas * 64} chunks, wall {wall:.3f}s, CPU {cpu:.3f}s')
        for name, digest in zip(('sections', 'light', 'heightmaps'), hashes):
            print(name, digest.hexdigest())
        start = process_time()
        await asyncio.sleep(idle_seconds)
        print(f'CPU during {idle_seconds}s idle: {process_time() - start:.4f}s')
        gc.collect()
        report_memory('idle')
    finally:
        await server.shutdown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--areas', type=int, default=4)
    parser.add_argument('--report-every', type=int, default=0, metavar='AREAS',
                        help='sample memory and cache budgets every N areas (0 disables)')
    parser.add_argument('--idle-seconds', type=int, default=2, help='idle CPU observation time')
    args = parser.parse_args()
    if not 0 <= args.report_every <= 256 or not 1 <= args.idle_seconds <= 3600:
        parser.error('report-every must be 0..256 and idle-seconds must be 1..3600')
    if not 1 <= args.areas <= 256 or not 1 <= args.workers <= 64:
        parser.error('areas must be 1..256 and workers must be 1..64')
    asyncio.run(run(args.workers, args.areas, report_every=args.report_every, idle_seconds=args.idle_seconds))
