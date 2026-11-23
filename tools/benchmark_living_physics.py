"""Local terrestrial-motion benchmark, not process RAM/player capacity."""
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
from mcserver import Server,PlatformGenerator
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule,living_entity_types
from mcserver.modules.living_physics import LivingPhysicsModule


def retained():
    gc.collect();return tracemalloc.get_traced_memory()[0]


async def run(count,memory):
    server=Server();world=server.create_instance('world',PlatformGenerator(radius=128))
    entities=LivingEntitiesModule(max_entities=count,auto_tick=False);server.install(entities)
    interaction_data();living_entity_types() # shared imports/metadata/store/entities excluded
    bodies=[entities.create(world,'zombie',((n%32)*2+.5,68.,(n//32)*2+.5)) for n in range(count)]
    if memory:tracemalloc.start();baseline=retained()
    motion=LivingPhysicsModule(entities,max_entities=count,auto_tick=False)
    handle=server.install(motion)
    for entity in bodies:motion.track(entity)
    tracked=retained() if memory else None
    durations=[];steps=0;maximum=0;tasks_before=len(asyncio.all_tasks())
    while motion._queue:
        start=time.perf_counter();processed=await motion.step();steps+=1;maximum=max(maximum,processed)
        if not memory:durations.append((time.perf_counter()-start)*1000)
        await asyncio.sleep(0)
        if steps>count*100:raise RuntimeError('motion did not settle')
    asleep=retained() if memory else None
    tasks_after=len(asyncio.all_tasks());peak=tracemalloc.get_traced_memory()[1]-baseline if memory else None
    await handle.aclose()
    closed=retained() if memory else None
    result={'python':platform.python_version(),'count':count,'views':0,'steps':steps,
        'max_bodies_in_step':maximum,'queued_after_settle':len(motion._queue),
        'worker_after_settle':motion._worker is not None,'tasks_with_main_before_after':[tasks_before,tasks_after],
        'notice':'No sockets/viewers/AI. Existing entities, imports and shared collision/type metadata excluded. Fair count/time limits may slow simulated time at load. Not RSS/player capacity.'}
    if memory:
        result['tracemalloc']={'tracked_above_baseline':tracked-baseline,'asleep_above_baseline':asleep-baseline,
            'peak_above_baseline':peak,'closed_above_baseline':closed-baseline}
        tracemalloc.stop()
    else:
        ordered=sorted(durations)
        result['step_ms']={'mean':sum(durations)/len(durations),'p95':ordered[int((len(ordered)-1)*.95)],'max':max(durations)}
        result['timing_notice']='tracing off, includes one bounded step and empty-view refresh; work_ms is soft, not a hard event-loop latency bound'
    await server.shutdown();return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=128)
    parser.add_argument('--memory',action='store_true');args=parser.parse_args()
    if not 1<=args.count<=4096:parser.error('--count must be 1..4096')
    print(json.dumps(asyncio.run(run(args.count,args.memory)),indent=2))
