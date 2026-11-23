"""Scoped animal-policy allocations; excludes process RAM and player capacity."""
from pathlib import Path
import argparse
import asyncio
import gc
import json
import sys
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import Server, ServerConfig
from mcserver.modules.entity_age import EntityAgeModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.farm_animals import FarmAnimalsModule, _Love
from mcserver.modules.player_inventory import PlayerInventoryModule


def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def main(count):
    server = Server(ServerConfig(host='127.0.0.1', port=0))
    inventory = PlayerInventoryModule()
    entities = LivingEntitiesModule()
    server.install(inventory)
    server.install(entities)
    age = EntityAgeModule(entities)
    server.install(age)
    tracemalloc.start()
    before = retained()
    cold = server.install(FarmAnimalsModule(inventory, entities, age))
    cold_bytes = retained() - before
    tracemalloc.stop()
    await cold.aclose()
    tracemalloc.start()
    before = retained()
    farm = FarmAnimalsModule(inventory, entities, age)
    server.install(farm)
    warm_bytes = retained() - before
    tracemalloc.stop()
    assert not farm._love and not farm._busy
    assert farm.queue.worker is None and farm.rewards.queue.worker is None
    tracemalloc.start()
    before = retained()
    records = [_Love(600) for _ in range(count)]
    record_bytes = retained() - before
    tracemalloc.stop()
    await server.shutdown()
    assert not farm.queue.slots and not farm.rewards.pending_count
    print(json.dumps({
        'python': sys.version.split()[0], 'count': count,
        'cold_policy_bytes': cold_bytes, 'warm_empty_policy_bytes': warm_bytes,
        'initial_records_and_list_bytes': record_bytes,
        'record_object_size': sys.getsizeof(records[0]),
        'scope': 'Imports, server, inventory, entities and growth providers precede tracing. '
                 'Cold setup includes first farm-data load; warm empty setup includes removable '
                 'context and callbacks. Record measurement includes initial love records and list. '
                 'Actors, maps, deadline slots, paths, active counters, network, RSS and capacity excluded.'
    }, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=1000)
    args = parser.parse_args()
    if not 1 <= args.count <= 100000:
        parser.error('count must be 1..100000')
    asyncio.run(main(args.count))
