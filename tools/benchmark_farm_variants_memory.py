"""Measure extra Python allocations for farm model metadata with no viewers."""
import argparse
import asyncio
import gc
import json
from pathlib import Path
import sys
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import Server
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.farm_variants import FarmVariantsModule


def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def measure(count):
    server = Server()
    world = server.create_instance('benchmark')
    entities = LivingEntitiesModule(max_entities=count, auto_tick=False)
    server.install(entities)
    animals = [entities.create(world, 'pig', (0.5, 64., .5)) for _ in range(count)]
    world.get_biome(0, 64, 0)
    baseline_tasks = set(asyncio.all_tasks())
    result = {'python': sys.version.split()[0], 'animals': count}
    try:
        for label in ('cold', 'warm'):
            tracemalloc.start()
            base = retained()
            variants = FarmVariantsModule(entities)
            handle = server.install(variants)
            installed = retained()
            result[label+'_setup_bytes'] = installed - base
            if label == 'warm':
                for animal in animals:
                    variants.initialize(animal)
                default_models = retained()
                assert not variants._states
                result['default_models_bytes'] = default_models - installed
                for animal in animals:
                    await variants.set_variant(animal, 'cold')
                assert len(variants._states) == count
                result['nondefault_models_bytes'] = retained() - default_models
                for animal in animals:
                    await variants.set_variant(animal, 'temperate')
                assert not variants._states
                result['after_reset_bytes'] = retained() - default_models
            assert set(asyncio.all_tasks()) == baseline_tasks
            await handle.aclose()
            del variants, handle
            tracemalloc.stop()
    finally:
        tracemalloc.stop()
        await server.shutdown()
    result['extra_idle_tasks'] = 0
    result['scope'] = 'Retained tracemalloc deltas. Actors and world pre-exist. No sockets or viewers.'
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=1000)
    args = parser.parse_args()
    if not 1 <= args.count <= 4096:
        parser.error('--count must be between 1 and 4096')
    asyncio.run(measure(args.count))
