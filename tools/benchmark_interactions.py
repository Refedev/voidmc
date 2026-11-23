"""Interaction metadata / bounded planning benchmark, not real-player capacity."""
import argparse
import gc
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,PlatformGenerator,LandscapeGenerator
from mcserver.modules.block_rules import BlockInteractionRules


def current():gc.collect();return tracemalloc.get_traced_memory()[0]

def summary(values):
    return {'mean_ms':round(statistics.mean(values),3),'p95_ms':round(sorted(values)[max(0,int(len(values)*.95)-1)],3),'max_ms':round(max(values),3)}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=100);args=parser.parse_args()
    if not 1<=args.count<=1000:parser.error('count must be 1..1000')
    server=Server();terrain=LandscapeGenerator(42);world=server.create_instance('terrain',terrain)
    tracemalloc.start();baseline=current();rules=BlockInteractionRules();retained=current()-baseline;tracemalloc.stop()
    origin=(.5,terrain.spawn()[1]+1.62,.5)
    start=time.perf_counter_ns();cold=rules.bucket(world,origin,0,45,rules.data.items['water_bucket'],6.,lambda *args:True)
    cold_ms=(time.perf_counter_ns()-start)/1e6
    buckets=[]
    for _ in range(args.count):
        start=time.perf_counter_ns();plan=rules.bucket(world,origin,0,45,rules.data.items['water_bucket'],6.,lambda *args:True)
        buckets.append((time.perf_counter_ns()-start)/1e6)
    platform_world=server.create_instance('flat',PlatformGenerator(radius=16));placements=[];commits=[]
    for _ in range(args.count):
        start=time.perf_counter_ns();plan=rules.place(platform_world,(2,63,0),1,(.5,1.,.5),0,0,rules.data.by_name['oak_door'].default);planned=time.perf_counter_ns()
        platform_world.set_blocks(((*pos,state,rules.basic.fluid(state)) for pos,state in plan.changes.items()),expected=plan.expected)
        committed=time.perf_counter_ns();placements.append((planned-start)/1e6);commits.append((committed-planned)/1e6)
        removed=rules.break_block(platform_world,(2,64,0))
        platform_world.set_blocks(((*pos,state,rules.basic.fluid(state)) for pos,state in removed.changes.items()),expected=removed.expected)
    print(json.dumps({'python':platform.python_version(),'count':args.count,
        'measurement':'synchronous bounded plans without event hooks or network; metadata tracemalloc allocation is not RSS/player capacity',
        'shared_interaction_metadata_bytes':retained,'cold_landscape_bucket_plan_ms':round(cold_ms,3),
        'cold_bucket_found_target':cold is not None,'warm_bucket':summary(buckets),'door_plan':summary(placements),'door_atomic_commit':summary(commits)},indent=2))


if __name__=='__main__':main()
