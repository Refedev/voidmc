"""Optional furnace allocations/local completion cost, not RSS or capacity."""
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
from mcserver import Server
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from benchmark_vitals import Clock


def current():gc.collect();return tracemalloc.get_traced_memory()[0]


async def run(count,steps):
    server=Server();inventory=PlayerInventoryModule();server.install(inventory);clock=Clock()
    # Imports, inventory provider and common game-data precede tracing. This
    # includes the processing service's cold compact tables, no sockets/players.
    tracemalloc.start();baseline=current()
    module=ProcessingModule(inventory,max_furnaces=count,block_access=False,clock=clock)
    handle=server.install(module);installed=current()
    machines=[module.create() for _ in range(count)];stored=current()
    before=len(asyncio.all_tasks());await asyncio.sleep(.05)
    result={'python':platform.python_version(),'furnaces':count,'viewers':0,
        'measurement':'tracemalloc retained allocations, not process RAM or player capacity; imports, server, inventory provider and common game-data excluded; no sockets/world chunks/viewers',
        'service_and_cold_processing_tables_bytes':installed-baseline,'empty_furnaces_and_leases_bytes':stored-installed,
        'idle_tasks_with_main_before_after':[before,len(asyncio.all_tasks())],
        'idle_worker':module.queue.worker is not None,'idle_pending':len(module.queue.pending),
        'idle_capacity_keys':len(module.queue.slots)}
    ore=inventory.item('raw_iron');coal=inventory.item('coal')
    for machine in machines:
        await module.set_item(machine,0,ore);await module.set_item(machine,1,coal)
    await asyncio.sleep(0);active=current()
    result.update(active_additional_bytes=active-stored,active_worker=module.queue.worker is not None,
        active_tasks_with_main=len(asyncio.all_tasks()),active_deadlines=len(module.queue.pending))
    module.queue.auto=False;module.queue.wake.set();worker=module.queue.worker
    if worker is not None:await asyncio.wait_for(asyncio.shield(worker),5)
    clock.now=module.origin+1601*.05;batches=0
    while module.queue.pending:
        if module.queue.error:raise RuntimeError(module.queue.error)
        await module.queue.step();batches+=1
        if batches>count+1:raise RuntimeError('furnaces did not settle')
    await asyncio.sleep(0);settled=current()
    result['settled']={'retained_bytes_above_empty_furnaces':settled-stored,'manual_batches':batches,
        'pending':len(module.queue.pending),'worker':module.queue.worker is not None,
        'capacity_keys':len(module.queue.slots),
        'all_outputs_once':all(m.items==(None,None,inventory.item('iron_ingot')) and sum(m.used_recipes.values())==1 for m in machines),
        'all_energy_expired':all(m.state.burn==0 for m in machines)}
    if not result['settled']['all_outputs_once'] or not result['settled']['all_energy_expired']:raise RuntimeError('invalid benchmark state')
    tracemalloc.stop();samples=[];machine=machines[0]
    for _ in range(steps):
        # Reset numeric energy outside the timing region to measure the same
        # ignition+completion boundary each time, without a real 10s wait.
        machine.state.burn=machine.state.progress=0;machine.state.tick=module._now_tick()
        await module.set_item(machine,2,None);await module.set_item(machine,0,ore);await module.set_item(machine,1,coal)
        clock.now+=10.;started=time.perf_counter_ns();await module.advance(machine)
        samples.append((time.perf_counter_ns()-started)/1e6)
        if machine.items[2]!=inventory.item('iron_ingot'):raise RuntimeError('timing output missing')
    result['local_ignition_and_completion_ms']={'samples':steps,'mean':statistics.mean(samples),
        'p95':sorted(samples)[min(steps-1,int(.95*steps))],'maximum':max(samples),
        'scope':'one virtual furnace, controlled numeric reset outside timing; ignition+one completion+notification paths; no viewers/socket/real wait/tracing'}
    await handle.aclose();result['after_close']={'pending':len(module.queue.pending),'keys':len(module.queue.slots),
        'sessions':len(module._sessions),'worker':module.queue.worker is not None}
    await server.shutdown();return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);parser.add_argument('--steps',type=int,default=100)
    args=parser.parse_args()
    if not 1<=args.count<=4096 or args.steps<1:parser.error('count must be 1..4096; steps must be positive')
    print(json.dumps(asyncio.run(run(args.count,args.steps)),indent=2))
