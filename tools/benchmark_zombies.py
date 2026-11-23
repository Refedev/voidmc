"""Synthetic in-process zombie policy benchmark, not RAM/player capacity."""
import argparse
import asyncio
import gc
import json
from pathlib import Path
import platform
import sys
import time
import tracemalloc

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,PlatformGenerator,PlayerJoinEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.protocol.state import State
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.zombies import ZombieModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.block_rules import BlockInteractionRules
from mcserver.modules.combat import combat_data


class Writer:
    def __init__(self):self.closed=False
    def get_extra_info(self,key,default=None):return ('127.0.0.1',0) if key=='peername' else default
    def write(self,data):pass
    async def drain(self):pass
    def close(self):self.closed=True
    async def wait_closed(self):pass
    def is_closing(self):return self.closed


def retained():gc.collect();return tracemalloc.get_traced_memory()[0]


async def run(count,steps,memory):
    server=Server();world=server.create_instance('world',PlatformGenerator(radius=128),game_mode=0)
    entities=LivingEntitiesModule(max_entities=count,auto_tick=False);server.install(entities)
    motion=LivingPhysicsModule(entities,max_entities=count,auto_tick=False);server.install(motion)
    vitals=VitalsModule();server.install(vitals);BlockInteractionRules();combat_data()
    bodies=[entities.create(world,'zombie',((n%8)*2+8.5,64.,(n//8)*2+.5)) for n in range(count)]
    for entity in bodies:motion.track(entity)
    connection=Connection(server,asyncio.StreamReader(),Writer());connection.set_state(State.PLAY)
    connection.username='Benchmark';connection.uuid=offline_uuid('Benchmark');connection.entity_id=server.next_entity_id()
    handler=connection.play;handler.instance=world;handler.joined=True
    handler.x,handler.y,handler.z=.5,64.,.5;handler.player.game_mode=0
    handler.tracker.update(0,0,4);handler._confirmed_center=(0,0);handler._confirmed_radius=4
    player=handler.player;world.players.add(player);await server.events.emit(PlayerJoinEvent(player))
    vitals.get(player).invulnerable=True # keep scene alive; attack attempts cause no damage
    if memory:tracemalloc.start();baseline=retained()
    zombies=ZombieModule(motion,vitals,max_entities=count,auto_tick=False);handle=server.install(zombies)
    for entity in bodies:zombies.track(entity)
    tracked=retained() if memory else None
    samples=[];peak_jobs=peak_nodes=peak_cache=0;tasks_before=len(asyncio.all_tasks())
    for _ in range(steps):
        start=time.perf_counter();await zombies.tick()
        if not memory:samples.append((time.perf_counter()-start)*1000)
        jobs=[brain.search for brain in zombies._brains.values() if brain.search is not None]
        peak_jobs=max(peak_jobs,len(jobs));peak_nodes=max([peak_nodes]+[len(job.cost) for job in jobs])
        peak_cache=max([peak_cache]+[len(job.cache) for job in jobs])
        jobs.clear() # observation must not keep searches alive after policy close
        await motion.step();await asyncio.sleep(0)
    warm=retained() if memory else None
    peak=tracemalloc.get_traced_memory()[1]-baseline if memory else None
    await handle.aclose();closed=retained() if memory else None
    result={'python':platform.python_version(),'count':count,'steps':steps,'peak_live_searches':peak_jobs,
        'peak_nodes_per_search_observed':peak_nodes,'peak_read_cache_entries_observed':peak_cache,
        'tasks_with_main_before_after':[tasks_before,len(asyncio.all_tasks())],
        'notice':'Manual scheduling, one in-process invulnerable mock player; no socket/render/GUI. Existing entities/physics/vitals and warmed shared metadata excluded; zombie JSON/service included. Not RSS/player capacity.'}
    if memory:
        result['tracemalloc']={'tracked_bytes':tracked-baseline,'warm_bytes':warm-baseline,'peak_bytes':peak,'closed_bytes':closed-baseline};tracemalloc.stop()
    else:
        ordered=sorted(samples);result['brain_tick_ms']={'mean':sum(samples)/len(samples),'p95':ordered[int((len(ordered)-1)*.95)],'max':max(samples)}
        result['timing_notice']='tracing off; brain API turn includes instantaneous mock network writes, excludes subsequent physics.step; work_ms is soft, not a latency guarantee'
    await server.shutdown();return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=32)
    parser.add_argument('--steps',type=int,default=80);parser.add_argument('--memory',action='store_true')
    args=parser.parse_args()
    if not 1<=args.count<=256 or not 1<=args.steps<=10000:parser.error('count1..256,steps1..10000')
    print(json.dumps(asyncio.run(run(args.count,args.steps,args.memory)),indent=2))
