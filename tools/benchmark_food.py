"""Opt-in nutrition policy allocations and local completion costs, never RSS."""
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
from mcserver import Server,ServerConfig,PlatformGenerator,PlayerJoinEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.food import FoodModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.protocol.state import State
from benchmark_vitals import Writer,Clock


def current():gc.collect();return tracemalloc.get_traced_memory()[0]


async def run(count,steps):
    server=Server(ServerConfig(max_players=count,view_distance=2))
    world=server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
    clock=Clock();inventory=PlayerInventoryModule();server.install(inventory)
    vitals=VitalsModule(clock=clock);server.install(vitals);connections=[]
    for index in range(count):
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Food'+str(index);c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        h=c.play;h.instance=world;h.joined=True;h.player.game_mode=0
        h.x,h.y,h.z=.5,64.,.5;h.on_ground=True;world.players.add(h.player);connections.append(c)
        await server.events.emit(PlayerJoinEvent(h.player))
    # Existing connections, inventory/health states, imports and their initial
    # writes are excluded. Let completed timeout handles leave the event loop.
    await asyncio.sleep(0);gc.collect();tracemalloc.start();baseline=current()
    effects=StatusEffectsModule(vitals,max_players=count);server.install(effects)
    meta=MetabolismModule(vitals,effects=effects,max_players=count);server.install(meta)
    food=FoodModule(inventory,vitals,effects=effects,max_users=count);server.install(food)
    installed=current()
    for c in connections:await meta.on_join(PlayerJoinEvent(c.play.player))
    states=current();before=len(asyncio.all_tasks());revision=sum(s.revision for s in vitals._states.values())
    await asyncio.sleep(.05)
    result={'python':platform.python_version(),'players':count,'policy_setup_and_cold_food_data_bytes':installed-baseline,
        'metabolic_records_bytes':states-installed,'idle_tasks_with_main_before_after':[before,len(asyncio.all_tasks())],
        'idle_workers':[food.queue.worker is not None,effects.queue.worker is not None,meta.queue.worker is not None],
        'idle_pending':[len(food.queue.pending),len(effects.queue.pending),len(meta.queue.pending)],
        'idle_health_changed':revision!=sum(s.revision for s in vitals._states.values())}
    apple=inventory.item('apple',2)
    for c in connections:
        player=c.play.player;inventory.inventories[player].slots[36]=apple
        state=vitals.get(player);state.food=10;state.saturation=0.
        if not await food.begin(player):raise RuntimeError('benchmark use rejected')
    await asyncio.sleep(0);active=current()
    result.update(active_uses=len(food._uses),active_keys=len(food.queue.slots),
        active_use_bytes=active-states,active_tasks_with_main=len(asyncio.all_tasks()),
        active_food_worker=food.queue.worker is not None)
    # The memory phase observes a real automatic worker above. Completion is
    # stepped explicitly after stopping that worker, using a deterministic clock.
    food.queue.auto=False;food.queue.wake.set();worker=food.queue.worker
    if worker is not None:await asyncio.wait_for(asyncio.shield(worker),5.)
    clock.now+=1.601;batches=0
    while food.queue.pending:
        if food.queue.error:raise RuntimeError(food.queue.error)
        await food.queue.step();batches+=1
        if batches>count+1:raise RuntimeError('completion failed to settle')
    await asyncio.sleep(0);settled=current()
    result['completion']={'manual_batches':batches,'retained_bytes_above_initial_records':settled-states,
        'pending':[len(food.queue.pending),len(effects.queue.pending),len(meta.queue.pending)],
        'uses':len(food._uses),'dirty':len(food._dirty),'food_keys':len(food.queue.slots),
        'food_worker':food.queue.worker is not None,
        'empty_map_shallow_bytes':{'uses':sys.getsizeof(food._uses),'pending':sys.getsizeof(food.queue.pending),
            'keys':sys.getsizeof(food.queue.slots),'dirty':sys.getsizeof(food._dirty)},
        'all_items_spent_once':all(inventory.inventories[c.play.player].held.count==1 for c in connections)}
    tracemalloc.stop();samples=[]
    for index in range(steps):
        player=connections[index%count].play.player;inventory.inventories[player].slots[36]=apple
        state=vitals.get(player);state.food=10;state.saturation=0.
        if not await food.begin(player):raise RuntimeError('timing use rejected')
        clock.now+=1.601;started=time.perf_counter_ns();await food.queue.step()
        samples.append((time.perf_counter_ns()-started)/1e6)
    result['local_completion_ms']={'samples':steps,'mean':statistics.mean(samples),
        'p95':sorted(samples)[min(steps-1,int(.95*steps))],'maximum':max(samples)}
    for c in connections:await c.play.on_close();await c.close()
    await server.shutdown()
    result['cleanup']={'metabolic_records':len(meta._states),'uses':len(food._uses),'effects':len(effects._players),
        'queue_keys':[len(food.queue.slots),len(effects.queue.slots),len(meta.queue.slots)],
        'workers':[food.queue.worker is not None,effects.queue.worker is not None,meta.queue.worker is not None]}
    result['notice']='tracemalloc Python allocations, not RSS/player capacity. Imports, existing connections, inventory/health states, shared game data and initial writes excluded. Mock writers, no sockets/viewers/compression/rendering. Cold food/effect/metabolic data included in setup. Idle policies automatic; active memory includes automatic worker; deterministic completion is manually stepped. Timing tracing off, one meal completion with async callback/send overhead, excludes real use-duration wait and start.'
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);parser.add_argument('--steps',type=int,default=100)
    args=parser.parse_args()
    if not 1<=args.count<=4096 or not 1<=args.steps<=1000:parser.error('count must be 1..4096; steps 1..1000')
    print(json.dumps(asyncio.run(run(args.count,args.steps)),indent=2))
