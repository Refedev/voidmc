"""Retained Python allocations of the optional passive policy with no connections."""
import asyncio
import gc
import json
from pathlib import Path
import sys
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import Server
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.passive_spawning import PassiveSpawningModule


def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def main():
    server = Server()
    world = server.create_instance('benchmark')
    entities = LivingEntitiesModule()
    server.install(entities)
    lighting = LightingModule(world)
    server.install(lighting)
    current_tasks = set(asyncio.all_tasks())
    estimates = []
    for _ in range(2):
        tracemalloc.start()
        baseline = retained()
        policy = PassiveSpawningModule(entities, lighting, world)
        handle = server.install(policy)
        await asyncio.sleep(0)
        assert policy._worker is None and policy._collision is None and set(asyncio.all_tasks()) == current_tasks
        estimates.append(retained() - baseline)
        await handle.aclose()
        assert not hasattr(server, '_instance_removal_observers')
        tracemalloc.stop()
    await server.shutdown()
    print(json.dumps({'python': sys.version.split()[0], 'empty_cold_bytes': estimates[0], 'empty_warm_bytes': estimates[1],
                      'extra_idle_tasks': 0, 'scope': 'Retained tracemalloc deltas after provider setup. No players or animals.'}, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
