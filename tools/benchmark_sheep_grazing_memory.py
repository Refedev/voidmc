"""Retained Python allocations of opt-in sheep grazing, without loaded viewers."""
from pathlib import Path
import argparse,asyncio,gc,json,sys,tracemalloc
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.animal_products import AnimalProductsModule
from mcserver.modules.entity_age import EntityAgeModule
from mcserver.modules.sheep_grazing import SheepGrazingModule

def current():
    gc.collect();return tracemalloc.get_traced_memory()[0]

async def main(count):
    server=Server(ServerConfig(host='127.0.0.1',port=0));world=server.create_instance('world')
    inventory=PlayerInventoryModule();server.install(inventory)
    entities=LivingEntitiesModule(max_entities=max(128,count));server.install(entities)
    products=AnimalProductsModule(inventory,entities);server.install(products)
    age=EntityAgeModule(entities);server.install(age)
    tasks=set(asyncio.all_tasks())
    tracemalloc.start();before=current()
    policy=SheepGrazingModule(products,age,max_active=count);server.install(policy)
    empty=current()-before;tracemalloc.stop()
    actors=[entities.create(world,'sheep',(i%32+.5,64.,i//32+.5),max_health=8.) for i in range(count)]
    tracemalloc.start();before=current()
    for actor in actors:policy.track(actor)
    paused=current()-before
    assert len(policy._records)==count and all(r.paused is not None for r in policy._records.values())
    assert not policy.queue.pending and not policy.queue.slots and policy.queue.worker is None
    for actor in actors:policy.forget(actor)
    reset=current()-before;tracemalloc.stop()
    assert not policy._records and set(asyncio.all_tasks())==tasks
    await server.shutdown()
    assert policy.queue.worker is None and not hasattr(entities,'_cell_observers')
    print(json.dumps(dict(python=sys.version.split()[0],count=count,empty_policy_bytes=empty,
        paused_records_bytes=paused,after_forget_bytes=reset,idle_added_tasks=0,
        scope='Imports/server/world/inventory/living/products/age providers precede tracing; sheep data is already warm via products. Actors/list precede record tracing. Adult sheep have no ACK-loaded viewer; no running deadlines, baby ages, physics, active meals, sockets or RSS/player capacity measured.'),indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);args=parser.parse_args()
    if not 1<=args.count<=4096:parser.error('count must be 1..4096')
    asyncio.run(main(args.count))
