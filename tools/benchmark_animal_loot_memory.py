"""Scoped empty loot-policy allocations. This is not process RAM or capacity."""
from pathlib import Path
import asyncio,gc,json,sys,tracemalloc
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.animal_loot import AnimalLootModule

def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]

async def main():
    server=Server(ServerConfig(host='127.0.0.1',port=0))
    inventory=PlayerInventoryModule();server.install(inventory)
    entities=LivingEntitiesModule();server.install(entities)
    items=ItemEntitiesModule(inventory);server.install(items)
    vitals=VitalsModule();server.install(vitals)
    xp=ExperienceModule(vitals);server.install(xp)
    tasks=set(asyncio.all_tasks())
    tracemalloc.start();before=retained()
    cold=server.install(AnimalLootModule(entities,items=items,experience=xp))
    cold_bytes=retained()-before;tracemalloc.stop();await cold.aclose()
    tracemalloc.start();before=retained()
    policy=AnimalLootModule(entities,items=items,experience=xp);server.install(policy)
    warm_bytes=retained()-before;tracemalloc.stop()
    assert not policy._credit and not policy._notices and policy.queue.worker is None
    assert tasks==set(asyncio.all_tasks())
    await server.shutdown()
    assert not policy._credit and not policy._pending and not policy.queue.slots
    print(json.dumps(dict(python=sys.version.split()[0],cold_policy_bytes=cold_bytes,
        warm_empty_policy_bytes=warm_bytes,idle_added_tasks=0,
        scope='Imports/server/inventory/entities/items/vitals/XP providers precede tracing. Cold includes first animal-loot data load. Warm empty policy includes removable context/callbacks. Active actors, credit maps, pending drops, network, RSS and player capacity excluded.'),indent=2))

if __name__=='__main__':asyncio.run(main())
