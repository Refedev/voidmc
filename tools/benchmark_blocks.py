"""Retained Python allocations for block storage, not RSS/player capacity."""
import gc
import json
import sys
import tracemalloc
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import Server, ServerConfig


def current():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


def main():
    s = Server(ServerConfig(block_store_chunks=1000, chunk_cache_bytes=0))
    i = s.create_instance('blocks')
    tracemalloc.start()
    baseline = current()
    for x in range(1000):
        i.get_block(x*16, 0, 0)
    empty = current()
    for x in range(1000):
        i.set_block(x*16, 0, 0, 1)
    changed = current()
    count = i.modified_chunk_count
    i.reset_blocks()
    reset = current()
    print(json.dumps({
        'measurement': 'tracemalloc retained Python allocations; excludes imports, server construction and real sockets',
        'empty_1000_chunk_reads_bytes': empty-baseline,
        'modified_chunks': count,
        'one_changed_block_per_chunk_bytes': changed-empty,
        'after_reset_delta_bytes': reset-baseline,
    }, indent=2))


if __name__ == '__main__':
    main()
