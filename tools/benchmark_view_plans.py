"""Compare retained coordinate plans while the first chunk batch awaits ACK.

Run python -m tools.benchmark_view_plans from the repository root.
Packet bytes, IO, executor work and tasks are intentionally out of scope.
"""
import gc
from itertools import batched, islice
import tracemalloc

from mcserver.world.chunk_tracker import AckMask, ChunkTracker


def eager(radius, size, depth):
    # b2fc8d1 kept both the radial list and every batch slice in the coroutine.
    coordinates, _ = ChunkTracker().update(1000, -1000, radius)
    return coordinates, [coordinates[i:i + size] for i in range(0, len(coordinates), size)]


def streaming(radius, size, depth):
    coordinates, _ = ChunkTracker().plan(1000, -1000, radius)
    pending = batched(coordinates, size)
    return pending, list(islice(pending, depth + 1))


def retained(factory, radius, count=20):
    factory(radius, 16, 2)  # Warm the per-radius shared index.
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        plans = [factory(radius, 16, 2) for _ in range(count)]
        gc.collect()
        return round((tracemalloc.get_traced_memory()[0] - base) / len(plans))
    finally:
        tracemalloc.stop()


if __name__ == '__main__':
    print('Retained Python bytes per coordinate plan, excluding shared index, packets and tasks')
    for radius in (2, 8, 16, 32):
        old = retained(eager, radius)
        new = retained(streaming, radius)
        mask = AckMask((0, 0), radius)
        print(f'radius {radius:2d}  eager {old:7d}  streamed {new:6d}  optional ACK mask payload {len(mask.bits)}')
