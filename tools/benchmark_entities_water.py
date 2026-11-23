"""Opt-in entity/water Python allocations and local planning costs; not RSS."""
import argparse
import asyncio
import gc
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig,PlatformGenerator
from mcserver.interaction_data import interaction_data
from mcserver.game_data import game_data
from mcserver.modules.entities import LivingEntitiesModule,living_entity_types
from mcserver.modules.fluids import WaterFlowModule
from mcserver.world.water import _wall_open


class Clock:
    def __init__(self):self.now=1000.
    def __call__(self):return self.now


def current():gc.collect();return tracemalloc.get_traced_memory()[0]


async def settle(module,clock):
    peak_pending=module.pending_count;peak_tickets=len(module._tickets);steps=0
    while module.pending_count:
        if module.paused_reason:raise RuntimeError(module.paused_reason)
        clock.now+=.251;await module.tick();steps+=1
        peak_pending=max(peak_pending,module.pending_count);peak_tickets=max(peak_tickets,len(module._tickets))
        if steps>10000:raise RuntimeError('water did not settle')
    return {'steps':steps,'peak_pending_after_steps':peak_pending,'peak_distinct_keys_after_steps':peak_tickets}


async def run(count,steps):
    server=Server(ServerConfig(block_store_chunks=1024))
    world=server.create_instance('platform',PlatformGenerator(radius=128))
    interaction_data();game_data()  # shared block/item metadata excluded
    clock=Clock();tracemalloc.start();baseline=current()
    entities=LivingEntitiesModule(max_entities=count,clock=clock)
    entity_handle=server.install(entities)
    water=WaterFlowModule(clock=clock);water_handle=server.install(water)
    installed=current();living_entity_types();registry=current()
    for index in range(count):entities.create(world,'zombie',((index%32)*2+.5,64.,(index//32)*2+.5))
    stored=current();tasks_before=len(asyncio.all_tasks())
    await asyncio.sleep(.05);tasks_idle=len(asyncio.all_tasks());after_idle=current()
    result={'python':platform.python_version(),'entities':count,'viewers':0,
            'setup_bytes':installed-baseline,'cold_living_type_registry_bytes':registry-installed,
            'living_entities_bytes':stored-registry,'after_idle_minus_before_bytes':after_idle-stored,
            'entity_cells':len(entities._cells),'tasks_with_main_before_after_idle':[tasks_before,tasks_idle],
            'workers_after_idle':[entities._worker is not None,water._worker is not None]}
    tracemalloc.stop();water.auto_tick=False
    tracemalloc.start();before_water=current();tracemalloc.reset_peak()
    source=water.rules.water.default
    await water.set_block(world,(0,64,0),source);spread=await settle(water,clock)
    settled=current();peak=tracemalloc.get_traced_memory()[1]
    fluid_cells=sum(section.fluids for chunk in world._modified.values() for section in chunk._sections.values())
    result['water']={'spread':spread,'stable_fluid_cells':fluid_cells,'modified_chunks':world.modified_chunk_count,
                     'retained_bytes_including_blocks_and_shared_shape_cache':settled-before_water,
                     'peak_bytes_including_transient_plans':peak-before_water,
                     'pending_after_settle':water.pending_count,'reserved_after_settle':water.reserved_count,
                     'shape_cache_entries':_wall_open.cache_info().currsize}
    await water.set_block(world,(0,64,0),0);retract=await settle(water,clock)
    result['water']['retract']=retract
    result['water']['fluid_cells_after_retract']=sum(section.fluids for chunk in world._modified.values() for section in chunk._sections.values())
    result['water']['heap_and_keys_after_retract']=[len(water._heap),len(water._tickets)]
    result['water']['retained_bytes_after_retract']=current()-before_water
    tracemalloc.stop()
    timing=server.create_instance('timing',PlatformGenerator(radius=256));samples=[]
    for index in range(steps):
        x,z=(index%10)*20-90,(index//10)*20-90
        timing.set_block(x,64,z,source,fluid=True)
        started=time.perf_counter_ns();plan=water.rules.plan(timing,(x,64,z))
        timing.set_blocks(((a,b,c,state,water.rules.basic.fluid(state)) for (a,b,c),state in plan.changes.items()),expected=plan.expected)
        samples.append((time.perf_counter_ns()-started)/1000000)
    result['local_plan_and_atomic_commit_ms']={'samples':steps,'mean':statistics.mean(samples),
        'p95':sorted(samples)[min(steps-1,int(steps*.95))],'maximum':max(samples)}
    water.auto_tick=True
    await entity_handle.aclose();await water_handle.aclose()
    result['cleanup']={'entities':len(entities._entities),'entity_cells':len(entities._cells),
        'viewers':len(entities._viewers),'water_pending':water.pending_count,'water_keys':len(water._tickets),
        'entity_worker':entities._worker is not None,'water_worker':water._worker is not None}
    await server.shutdown()
    result['notice']='tracemalloc Python allocations, not RSS/player capacity; imports, existing Server/Instance and shared block/item metadata excluded; no viewers/sockets/compression/rendering/item drops; water timing excludes scheduler/network and tracing is off'
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);parser.add_argument('--steps',type=int,default=100)
    args=parser.parse_args()
    if not 1<=args.count<=4096 or not 1<=args.steps<=100:parser.error('count must be 1..4096; steps must be 1..100')
    print(json.dumps(asyncio.run(run(args.count,args.steps)),indent=2))
