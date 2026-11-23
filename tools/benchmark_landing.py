"""Synthetic support lookup + landing arithmetic; no sockets/client/world tick."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,PlatformGenerator
from mcserver.world.player_collision import PlayerCollision
from mcserver.world.landing import supporting_block,landing_damage
from mcserver.modules.armor_enchantments import magic_absorb


def run(steps):
    server=Server();world=server.create_instance('world',PlatformGenerator(radius=32));solver=PlayerCollision(.6,1.8)
    cases=[]
    for i,name in enumerate(('stone','hay_block','honey_block','red_bed','slime_block','pointed_dripstone')):
        block=solver.data.by_name[name];state=block.default
        if name=='pointed_dripstone':state=block.state(vertical_direction='up',thickness='tip',waterlogged=False)
        x=i*2;world.set_block(x,63,0,state)
        top=max(box[4] for box in solver.data.boxes(state));cases.append(((x+.5,63+top,.5),state))
    samples=[];checksum=0.
    for i in range(steps):
        position,state=cases[i%len(cases)]
        start=time.perf_counter_ns();support=supporting_block(solver,world,position)
        if support is None or support[1]!=state:raise RuntimeError('Wrong support in synthetic workload')
        amount,kind=landing_damage(solver.data,state,18.,3.,1.)
        checksum+=magic_absorb(amount,12.)
        samples.append((time.perf_counter_ns()-start)/1e6)
    return {'steps':steps,'surfaces':len(cases),'checksum':checksum,
        'work_ms':{'mean':statistics.mean(samples),'p95':sorted(samples)[max(0,int(len(samples)*.95)-1)],'max':max(samples)},
        'method':'Prepared in-process platform columns; real native static shapes, support selection, fall arithmetic and 12-point absorption',
        'limits':'No sockets/GUI/cold terrain generation, event callbacks, Vitals or publication; not production latency/CPU or player capacity'}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--steps',type=int,default=2000);args=parser.parse_args()
    if not 1<=args.steps<=100000:parser.error('steps must be 1..100000')
    print(json.dumps(run(args.steps),indent=2))
