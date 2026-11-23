"""Retained Python allocations of empty product policy and sparse wool state."""
from pathlib import Path
import argparse,asyncio,gc,json,sys,tracemalloc
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.animal_products import AnimalProductsModule

def current():
    gc.collect();return tracemalloc.get_traced_memory()[0]

async def main(count):
    server=Server(ServerConfig(host='127.0.0.1',port=0));world=server.create_instance('world')
    inventory=PlayerInventoryModule();server.install(inventory)
    entities=LivingEntitiesModule(max_entities=max(128,count));server.install(entities)
    tasks=set(asyncio.all_tasks())
    tracemalloc.start();before=current()
    cold=server.install(AnimalProductsModule(inventory,entities))
    cold_bytes=current()-before;tracemalloc.stop();await cold.aclose()
    tracemalloc.start();before=current()
    policy=AnimalProductsModule(inventory,entities,max_changed=count);server.install(policy)
    warm_bytes=current()-before;tracemalloc.stop()
    actors=[entities.create(world,'sheep',(i%32+.5,64.,i//32+.5),max_health=8.) for i in range(count)]
    tracemalloc.start();before=current()
    for actor in actors:await policy.set_color(actor,'orange')
    changed=current()-before
    for actor in actors:await policy.set_color(actor,'white')
    reset=current()-before;tracemalloc.stop()
    assert not policy._states and set(asyncio.all_tasks())==tasks
    await server.shutdown()
    assert not policy._states and not hasattr(entities,'_metadata_providers')
    print(json.dumps(dict(python=sys.version.split()[0],count=count,cold_policy_bytes=cold_bytes,
        warm_empty_policy_bytes=warm_bytes,changed_map_bytes=changed,after_reset_bytes=reset,idle_added_tasks=0,
        scope='Imports/server/world/inventory/entities providers precede tracing. Cold includes first products data; warm setup includes callbacks and shared metadata/item tuples. Actors/list are created before sparse-map tracing. No viewers, active operations/drops, sockets or RSS/player capacity measured.'),indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--count',type=int,default=1000);args=p.parse_args()
    if not 1<=args.count<=4096:p.error('count must be 1..4096')
    asyncio.run(main(args.count))
