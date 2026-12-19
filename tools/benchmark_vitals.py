"""Opt-in vitality/idle state + melee microbenchmark, not player capacity."""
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
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.combat import PlayerCombatModule
from mcserver.protocol.state import State


class Writer:
    __slots__=('bytes','packets')
    def __init__(self):self.bytes=self.packets=0
    def get_extra_info(self,name):return ('127.0.0.1',25565)
    def write(self,data):self.bytes+=len(data);self.packets+=1
    async def drain(self):pass
    def close(self):pass
    async def wait_closed(self):pass


class Clock:
    def __init__(self):self.now=1000.
    def __call__(self):return self.now


def current():gc.collect();return tracemalloc.get_traced_memory()[0]


async def run(count,steps):
    server=Server(ServerConfig(max_players=count,view_distance=2))
    world=server.create_instance('arena',PlatformGenerator(radius=32),game_mode=0)
    connections=[]
    for i in range(count):
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Bench'+str(i);c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        h=c.play;h.instance=world;h.joined=True;h.x,h.y,h.z=.5+(i%2)*2,64.,.5
        h.player.game_mode=0;h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        world.players.add(h.player);connections.append(c)
    clock=Clock();tracemalloc.start();baseline=current()
    vitals=VitalsModule(clock=clock);handle=server.install(vitals);installed=current()
    for c in connections:await vitals.on_join(PlayerJoinEvent(c.play.player))
    initial_sync=current()
    # On Python 3.14 fast completed awaits may leave cancelled timeout handles
    # queued until the next loop turn. They are transient IO, not health state.
    await asyncio.sleep(0)
    states=current()
    combat=PlayerCombatModule(vitals,knockback=0);server.install(combat);combat_ready=current()
    tracemalloc.stop()
    tasks_before=len(asyncio.all_tasks());revision=sum(s.revision for s in vitals._states.values())
    await asyncio.sleep(.05)
    idle_changed=sum(s.revision for s in vitals._states.values())!=revision
    for c in connections:c.writer.packets=c.writer.bytes=0
    samples=[]
    start_time=clock.now
    for i in range(steps):
        clock.now=start_time+(i+1)*.6
        source=connections[i%count].play.player;target=connections[(i%count)^1].play.player
        # The benchmark advances a virtual clock faster than the event loop.
        # Process elapsed deadlines outside the attack/heal timing sample.
        await vitals.tick_combat()
        started=time.perf_counter_ns()
        if not await combat.attack(source,target):raise RuntimeError('benchmark attack rejected')
        if not await vitals.heal(target,1.):raise RuntimeError('benchmark heal rejected')
        samples.append((time.perf_counter_ns()-started)/1e6)
    result={'python':platform.python_version(),
        'measurement':'tracemalloc Python allocations, not RSS/player capacity; existing Server/Connection/player objects and imports excluded; initial HUD/IO and post-loop state measured separately; mock writers, no visibility matrix/sockets/rendering; timing tracing disabled',
        'players':count,'attack_heal_pairs':steps,'health_setup_bytes':installed-baseline,'health_states_bytes':states-installed,
        'health_initial_sync_bytes':initial_sync-installed,'post_loop_transient_release_bytes':initial_sync-states,
        'combat_setup_and_shared_data_bytes':combat_ready-states,'active_fighters_after':len(combat._fighters),
        'mean_pair_ms':round(statistics.mean(samples),3),'p95_pair_ms':round(sorted(samples)[max(0,int(steps*.95)-1)],3),
        'max_pair_ms':round(max(samples),3),'wire_packets':sum(c.writer.packets for c in connections),
        'wire_bytes':sum(c.writer.bytes for c in connections),'idle_health_changed':idle_changed,
        'tasks_before':tasks_before,'tasks_after':len(asyncio.all_tasks()),'pending_respawns':len(vitals._jobs)}
    queue=vitals._combat_queue
    if queue is None or not queue.worker:raise RuntimeError('missing combat deadlines')
    result.update(combat_pending=len(queue.pending),combat_heap_entries=len(queue.heap))
    clock.now+=16
    queue.wake.set()
    await asyncio.wait_for(queue.worker,10)
    result.update(combat_pending_after_timeout=len(queue.pending),
                  combat_tracked_after_timeout=sum(s.in_combat for s in vitals._states.values()),
                  tasks_after_timeout=len(asyncio.all_tasks()))
    if queue.slots or queue.worker or queue.error or result['combat_tracked_after_timeout']:
        raise RuntimeError('combat deadlines did not settle')
    await handle.aclose()
    result.update(health_states_after_close=len(vitals._states),fighters_after_close=len(combat._fighters),
        respawns_after_close=len(vitals._jobs),action_guards_after_close=len(getattr(server,'_action_guards',())),
        dependent_cleanups_after_close=len(handle._async_cleanups))
    for c in connections:await c.play.on_close();await c.close()
    await server.shutdown()
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000)
    parser.add_argument('--steps',type=int,default=100);args=parser.parse_args()
    if not 2<=args.count<=10000 or args.count%2 or not 1<=args.steps<=1000:parser.error('count must be even 2..10000; steps 1..1000')
    asyncio.run(run(args.count,args.steps))
