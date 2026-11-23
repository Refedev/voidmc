"""Synthetic collision work and Python allocations; not RSS/player capacity."""
import argparse
import gc
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,PlatformGenerator,PlayerMotionEvent
from mcserver.modules.player_motion import PlayerMotionModule


class Player:
    __slots__=('connection','instance','position','game_mode','movement_epoch','can_interact')
    def __init__(self,server,world):
        self.connection=SimpleNamespace(server=server);self.instance=world
        self.position=(.5,64.,.5);self.game_mode=0;self.movement_epoch=0;self.can_interact=True
    def has_chunk(self,cx,cz):return abs(cx)<=4 and abs(cz)<=4


def retained():gc.collect();return tracemalloc.get_traced_memory()[0]


def run(count,steps,memory):
    server=Server();world=server.create_instance('world',PlatformGenerator(radius=64),game_mode=0)
    players=[Player(server,world) for _ in range(count)]
    if memory:tracemalloc.start();baseline=retained()
    module=PlayerMotionModule(max_players=count);handle=server.install(module)
    cold=retained()-baseline if memory else None
    for player in players:module._ensure(player)
    states=retained()-baseline if memory else None
    samples=[];accepted=0
    for i in range(steps):
        p=players[i%count];event=PlayerMotionEvent(p,p.position,(.55,64.,.5),(0.,0.),False)
        start=time.perf_counter_ns();module.on_motion(event);samples.append((time.perf_counter_ns()-start)/1e6)
        accepted+=not event.cancelled
    if accepted!=steps:raise RuntimeError('Synthetic supported walk rejected')
    state_count=len(module._states);peak=tracemalloc.get_traced_memory()[1]-baseline if memory else None
    handle.uninstall();closed=retained()-baseline if memory else None
    if module._states or module._solvers or hasattr(server,'_player_motion'):raise RuntimeError('Teardown incomplete')
    result={'python':platform.python_version(),'players':count,'steps':steps,'accepted':accepted,
        'states_before_close':state_count,'states_after_close':len(module._states),
        'worker_tasks_created':0,'method':'Mock players with ACKed view over in-process PlatformGenerator; no sockets/GUI',
        'check_ms':{'mean':statistics.mean(samples),'p95':sorted(samples)[max(0,int(len(samples)*.95)-1)],'max':max(samples)},
        'tracemalloc':({'cold_module_and_shared_metadata_B':cold,'with_player_records_B':states,
            'peak_B':peak,'after_close_B':closed} if memory else None),
        'limits':{'cells_per_sweep':module.max_cells,'boxes_per_sweep':module.max_boxes,'players':module.max_players},
        'limitations':'Imports/server/world/mock players excluded; cold optional shared metadata included. Globals, module and world survive close. Not RSS/capacity/production latency. Traced timings not comparable to timing run.'}
    if memory:tracemalloc.stop()
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000)
    parser.add_argument('--steps',type=int,default=2000);parser.add_argument('--memory',action='store_true')
    args=parser.parse_args()
    if not 1<=args.count<=4096 or not 1<=args.steps<=100000:parser.error('count 1..4096, steps 1..100000')
    print(json.dumps(run(args.count,args.steps,args.memory),indent=2))
