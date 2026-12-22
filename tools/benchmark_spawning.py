"""Synthetic natural-spawn work/memory, not process RAM/player capacity."""
import argparse
import asyncio
import gc
import json
from pathlib import Path
import platform
import random
from statistics import median
import sys
import time
import timeit
import tracemalloc

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig,PlatformGenerator,PlayerJoinEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.protocol.state import State
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.zombies import ZombieModule
from mcserver.modules.spawning import ZombieSpawningModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.vitals import VitalsModule


class Writer:
    def __init__(self):self.closed=False
    def get_extra_info(self,key,default=None):return ('127.0.0.1',0) if key=='peername' else default
    def write(self,data):pass
    async def drain(self):pass
    def close(self):self.closed=True
    async def wait_closed(self):pass
    def is_closing(self):return self.closed


def retained():gc.collect();return tracemalloc.get_traced_memory()[0]


async def measure_space(steps):
    """Isolate a warm spawn-volume check from terrain, networking and population counts."""
    from mcserver.modules.wildlife import WildlifeSpawningModule

    server = Server(ServerConfig(worker_cores=1))
    try:
        world = server.create_instance("space")
        entities = LivingEntitiesModule(max_entities=1024, auto_tick=False)
        server.install(entities)
        wildlife = WildlifeSpawningModule(entities, world, auto_tick=False)
        server.install(wildlife)
        cache = {}

        def check():
            return wildlife._clear_space(world, "cow", (.5, 70., .5), cache=cache)

        samples = {}
        for count in (0, 32, 256, 1024):
            while len(entities._entities) < count:
                entities.create(world, "cow", (1024. + len(entities._entities), 70., .5))
            if not check():
                raise AssertionError("distant body blocked the empty spawn space")
            times = timeit.repeat(check, number=steps, repeat=5)
            samples[count] = round(median(times) * 1e6 / steps, 2)
        return {"python": platform.python_version(), "checks_per_run": steps, "runs": 5,
                "median_us_per_check_by_distant_count": samples}
    finally:
        await server.shutdown()


async def run(steps,memory):
    server=Server();world=server.create_instance('world',PlatformGenerator(radius=96),game_mode=0)
    world.time_of_day=18000
    entities=LivingEntitiesModule(max_entities=128,auto_tick=False);server.install(entities)
    motion=LivingPhysicsModule(entities,max_entities=128,auto_tick=False);server.install(motion)
    vitals=VitalsModule();server.install(vitals)
    zombies=ZombieModule(motion,vitals,auto_tick=False);server.install(zombies)
    light=LightingModule(world);server.install(light)
    connection=Connection(server,asyncio.StreamReader(),Writer());connection.set_state(State.PLAY)
    connection.username='Benchmark';connection.uuid=offline_uuid('Benchmark');connection.entity_id=server.next_entity_id()
    handler=connection.play;handler.instance=world;handler.joined=True;handler.x,handler.y,handler.z=.5,64.,.5
    handler.player.game_mode=0;handler.tracker.update(0,0,4);handler._confirmed_center=(0,0);handler._confirmed_radius=4
    player=handler.player;world.players.add(player);await server.events.emit(PlayerJoinEvent(player))
    if memory:tracemalloc.start();baseline=retained()
    spawning=ZombieSpawningModule(zombies,light,world,max_entities=4,max_per_instance=4,auto_tick=False,random_source=random.Random(42))
    handle=server.install(spawning);cold=retained() if memory else None
    samples=[];births=0;gap=0.;running=True
    async def monitor():
        nonlocal gap
        last=time.perf_counter()
        while running:
            await asyncio.sleep(0);now=time.perf_counter();gap=max(gap,(now-last)*1000);last=now
    observer=None if memory else asyncio.create_task(monitor())
    for _ in range(steps):
        started=time.perf_counter();births+=await spawning.tick()
        if not memory:samples.append((time.perf_counter()-started)*1000)
        await motion.step();await asyncio.sleep(0)
    warm=retained() if memory else None;peak=tracemalloc.get_traced_memory()[1]-baseline if memory else None
    running=False
    if observer is not None:await observer
    result={'python':platform.python_version(),'steps':steps,'seed':42,'births':births,'owned_before_close':len(spawning._owned),
        'source_cache_bytes':world.cache.bytes_used,'source_cache_entries':len(world.cache),
        'light_result_bytes':light.cache.bytes_used,'light_result_entries':len(light.cache),
        'light_prepared_bytes':light.prepared.bytes_used,'light_prepared_entries':len(light.prepared),
        'notice':'Manual scheduling; one mock player/night platform; no socket/render/GUI. Entities/physics/vitals/zombie/shared collision/light metadata preinstalled; cold spawn tables included. Warm/close retain world and bounded light/source caches. Not RSS/player capacity.'}
    await handle.aclose();closed=retained() if memory else None
    result['after_close']={'owned':len(spawning._owned),'pending':spawning._pending,'worker':spawning._worker is not None,
        'entities':len(entities.entities),'brains':len(zombies._brains),'motion_bodies':len(motion._bodies)}
    if memory:
        result['tracemalloc']={'cold_bytes':cold-baseline,'warm_bytes':warm-baseline,'peak_bytes':peak,'closed_bytes':closed-baseline}
        tracemalloc.stop()
    else:
        ordered=sorted(samples);result['tick_ms']={'mean':sum(samples)/len(samples),'p95':ordered[int((len(ordered)-1)*.95)],'max':max(samples)}
        result['observed_eventloop_gap_ms']=gap
        result['timing_notice']='tracing off; tick includes awaited light generation and spawn publication to immediate mock writer; physics.step excluded. Observed synthetic gap is not a hard latency guarantee.'
    await server.shutdown();return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--steps',type=int,default=160)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--memory',action='store_true')
    mode.add_argument('--space',action='store_true',help='time a cached spawn-space check with distant mobs')
    args=parser.parse_args()
    if not 1<=args.steps<=10000:parser.error('steps must be 1..10000')
    job=measure_space(args.steps) if args.space else run(args.steps,args.memory)
    print(json.dumps(asyncio.run(job),indent=2))
