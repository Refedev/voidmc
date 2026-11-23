"""Bounded terrain-cache allocations. These are not RSS or player capacity."""
import argparse
import gc
import json
from pathlib import Path
import platform
import sys
import tracemalloc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project-root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--count', type=int, default=128)
    args = parser.parse_args()
    if not 1 <= args.count <= 10000:
        parser.error('count must be 1..10000')
    sys.path.insert(0, str(args.project_root.resolve()))
    from mcserver import LandscapeGenerator, Server, ServerConfig

    # Imports and Server/registry construction are outside tracing. The cold
    # generator metadata, instance encoder, lazy curves and sample cache count.
    server = Server(ServerConfig(chunk_cache_bytes=128 * 1024, chunk_cache_entries=128))
    tracemalloc.start()

    def current():
        gc.collect()
        return tracemalloc.get_traced_memory()[0]

    baseline = current()
    generator = LandscapeGenerator(42)
    world = server.create_instance('terrain', generator)
    setup = current()
    maximum_bytes = maximum_entries = 0
    for index in range(args.count):
        world.chunk(index % 16 - 8, index // 16 - 2)
        maximum_bytes = max(maximum_bytes, world.cache.bytes_used)
        maximum_entries = max(maximum_entries, len(world.cache))
        if world.cache.bytes_used > world.cache.max_bytes or len(world.cache) > world.cache.max_entries:
            raise RuntimeError('snapshot cache exceeded configured limits')
    warm = current()
    peak = tracemalloc.get_traced_memory()[1]
    snapshot_bytes = world.cache.bytes_used
    snapshot_entries = len(world.cache)
    sample_cache = getattr(generator, '_samples', None)
    world.invalidate()
    after_invalidate = current()
    if world.modified_chunk_count or len(world.cache) or server._tasks:
        raise RuntimeError('terrain generation retained edits, snapshots after invalidate, or tasks')
    result = {
        'python': platform.python_version(), 'project_root': str(args.project_root.resolve()),
        'count': args.count,
        'measurement': 'tracemalloc Python allocations; imports and Server/registries excluded; cold generator metadata, instance encoder, curves and bounded caches included; no sockets or players; not RSS or capacity',
        'generator_and_instance_bytes': setup - baseline,
        'warm_retained_bytes': warm - baseline, 'peak_bytes': peak - baseline,
        'after_snapshot_invalidation_bytes': after_invalidate - baseline,
        'snapshot_cache': {'limit_bytes': world.cache.max_bytes, 'limit_entries': world.cache.max_entries,
            'last_bytes': snapshot_bytes, 'last_entries': snapshot_entries,
            'max_observed_bytes': maximum_bytes, 'max_observed_entries': maximum_entries},
        'sampler_cache': None if sample_cache is None else {
            'limit_bytes': sample_cache.max_bytes, 'limit_entries': sample_cache.max_entries,
            'bytes': sample_cache.bytes_used, 'entries': len(sample_cache)},
        'modified_chunks': world.modified_chunk_count, 'background_tasks': len(server._tasks),
    }
    tracemalloc.stop()
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
