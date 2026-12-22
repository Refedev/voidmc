"""Optional light pipeline timing/allocations; no sockets, RSS or capacity claim."""
import argparse
import asyncio
import gc
import hashlib
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import LandscapeGenerator, PlatformGenerator, Server
from mcserver.modules.lighting import LightingModule


async def measure_solver(args):
    """Use the same prepared 3x3 inputs as a worker. Exclude terrain preparation."""
    from mcserver.workers import _interp_context, _interp_light, _prepare_neighbor, generator_spec, halo_coords

    server = Server()
    try:
        world = server.create_instance('benchmark', LandscapeGenerator(42))
        encoder, generator = _interp_context(generator_spec(world))
        data, engine, _ = _interp_light(2_000_000)
        digest = hashlib.sha256()
        samples = []
        for i in range(args.count):
            cx, cz = 1 + 4 * (i // 3), (-4, 0, 4)[i % 3]
            halo = [_prepare_neighbor(encoder, generator, data, x, z)
                    for x, z in halo_coords(cx, cz)]
            if args.memory:
                gc.collect()
                tracemalloc.start()
                try:
                    lit = engine.solve_sync(halo, encoder)
                    samples.append(tracemalloc.get_traced_memory()[1])
                finally:
                    tracemalloc.stop()
            else:
                started = time.perf_counter()
                lit = engine.solve_sync(halo, encoder)
                samples.append((time.perf_counter() - started) * 1000)
            digest.update(lit.light_data)
            del lit, halo
        return {
            'python': platform.python_version(), 'count': args.count, 'seed': 42,
            'measurement': ('tracemalloc peak bytes per solve, not process RAM or player capacity'
                            if args.memory else 'milliseconds per synchronous light solve'),
            'excludes': 'generation, 3x3 halo preparation, worker transfers, network and rendering',
            'mean': round(statistics.mean(samples), 3), 'median': round(statistics.median(samples), 3),
            'max': round(max(samples), 3), 'light_sha256': digest.hexdigest(),
        }
    finally:
        await server.shutdown()


async def measure(args):
    server = Server()
    generator = {'landscape': lambda: LandscapeGenerator(42),
                 'platform': lambda: PlatformGenerator(radius=4), 'empty': lambda: None}[args.scene]()
    world = server.create_instance('benchmark', generator)
    coordinates = [(index % 4 - 2, index // 4 - 2) for index in range(args.count)]
    if args.memory:
        tracemalloc.start()

    def current():
        gc.collect()
        return tracemalloc.get_traced_memory()[0] if args.memory else None

    baseline = current()
    module = LightingModule(world)
    handle = server.install(module)
    setup = current()
    idle_before = len(asyncio.all_tasks())
    await asyncio.sleep(.02)
    idle_after = len(asyncio.all_tasks())
    samples, payload_sizes = [], []
    maximum_gap = maximum_tasks = 0
    monitoring = True

    async def monitor():
        nonlocal maximum_gap, maximum_tasks
        previous = time.perf_counter()
        while monitoring:
            await asyncio.sleep(0)
            now = time.perf_counter()
            maximum_gap = max(maximum_gap, now - previous)
            maximum_tasks = max(maximum_tasks, len(asyncio.all_tasks()))
            previous = now

    monitor_task = None if args.memory else asyncio.create_task(monitor())
    for cx, cz in coordinates:
        started = time.perf_counter()
        packet = await world.chunk_async(cx, cz)
        samples.append((time.perf_counter() - started) * 1000)
        payload_sizes.append(len(packet.section_data) + len(packet.heightmaps) + len(packet.light_data))
        del packet
        if module.cache.bytes_used > module.cache.max_bytes or module.prepared.bytes_used > module.prepared.max_bytes:
            raise RuntimeError('light cache exceeded its byte bound')
    monitoring = False
    if monitor_task is not None:
        await monitor_task
    cached = []
    for _ in range(100):
        started = time.perf_counter()
        packet = await world.chunk_async(*coordinates[-1])
        cached.append((time.perf_counter() - started) * 1000)
        del packet
    warm = current()
    peak = tracemalloc.get_traced_memory()[1] if args.memory else None
    caches = {'result_bytes': module.cache.bytes_used, 'result_entries': len(module.cache),
        'result_limit_bytes': module.cache.max_bytes, 'result_limit_entries': module.cache.max_entries,
        'prepared_bytes': module.prepared.bytes_used, 'prepared_entries': len(module.prepared),
        'prepared_limit_bytes': module.prepared.max_bytes, 'prepared_limit_entries': module.prepared.max_entries}
    await asyncio.sleep(0)
    if module._worker is not None or module.pending_count or module.dirty_count:
        raise RuntimeError('quiescent light pipeline retained work')
    await handle.aclose()
    closed = current()
    if world.lighting is not None or module._worker is not None or module._pending or module._dirty or module._resync:
        raise RuntimeError('lighting cleanup incomplete')

    def summary(values):
        return {'mean_ms': round(statistics.mean(values), 4),
                'p95_ms': round(sorted(values)[max(0, int(len(values)*.95)-1)], 4),
                'max_ms': round(max(values), 4)}

    result = {'python': platform.python_version(), 'scene': args.scene, 'count': args.count,
        'notice': 'Whole first-send light pipeline includes generation, metadata normalization, block encoding, heightmaps and sky/block solve; bounded caches warm; no sockets/players/render. Java is not used. No RSS/player capacity claim.',
        'cache': caches, 'idle_tasks_with_main_before_after': [idle_before, idle_after],
        'after_close': {'worker': module._worker is not None, 'requests': module.pending_count,
            'dirty': module.dirty_count, 'result_entries': len(module.cache), 'prepared_entries': len(module.prepared)},
        'mean_uncompressed_body_bytes': round(statistics.mean(payload_sizes))}
    if args.memory:
        result['tracemalloc'] = {'cold_service_and_tables_bytes': setup-baseline,
            'warm_retained_above_baseline_bytes': warm-baseline,
            'peak_above_baseline_bytes': peak-baseline, 'closed_above_baseline_bytes': closed-baseline,
            'notice': 'Imports and preconstructed Server/instance/encoder/generator excluded; cold light tables and service included. World remains alive; generator curves/sample cache and shared immutable light/empty metadata tables may remain after module close. Python allocations only, not process RAM or capacity. Timing disabled while tracing.'}
        tracemalloc.stop()
    else:
        result['first_send'] = summary(samples)
        result['same_chunk_cache_hit'] = summary(cached)
        result['observed_max_eventloop_gap_ms'] = round(maximum_gap * 1000, 4)
        result['active_tasks_with_main_monitor_worker'] = maximum_tasks
        result['timing_notice'] = 'perf_counter, tracing off; a synthetic sleep(0) monitor observes cooperative progress, not a production latency or hard work_ms bound. Generator/copy/individual section callbacks remain synchronous.'
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--scene', choices=('landscape', 'platform', 'empty'), default='landscape')
    parser.add_argument('--count', type=int, default=16)
    parser.add_argument('--memory', action='store_true')
    parser.add_argument('--solver', action='store_true',
                        help='measure only the synchronous landscape light solver and hash light packets')
    args = parser.parse_args()
    if not 1 <= args.count <= 1024:
        parser.error('count must be 1..1024')
    if args.solver and args.scene != 'landscape':
        parser.error('--solver requires --scene landscape')
    print(json.dumps(asyncio.run(measure_solver(args) if args.solver else measure(args)), indent=2))
