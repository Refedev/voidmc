"""Retained optional XP allocations and local pickup cost, never RSS/capacity."""
import argparse,asyncio,gc,json,platform,random,statistics,sys,time,tracemalloc
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig,PlayerJoinEvent,PlatformGenerator
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.protocol.state import State
from benchmark_vitals import Clock,Writer

def current():gc.collect();return tracemalloc.get_traced_memory()[0]

async def run(count,steps):
    server=Server(ServerConfig(view_distance=2));world=server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
    clock=Clock();vitals=VitalsModule(clock=clock);server.install(vitals)
    tracemalloc.start();baseline=current()
    module=ExperienceModule(vitals,max_orbs=count,physics=False,clock=clock,rng=random.Random(3))
    handle=server.install(module);installed=current();before=len(asyncio.all_tasks());await asyncio.sleep(.05)
    result={'python':platform.python_version(),'orbs':count,'viewers':0,
        'measurement':'tracemalloc retained Python allocations; imports/server/vitals/common data excluded; no socket/chunk/viewer/render; static orbs, physics disabled',
        'service_and_cold_xp_metadata_bytes':installed-baseline,'idle_tasks_with_main_before_after':[before,len(asyncio.all_tasks())],
        'idle_worker':module._worker is not None}
    for index in range(count):
        batch=module.reserve(world,7,(12.+index*3,65.,12.),velocity=(0.,0.,0.));batch.commit()
    del batch
    await asyncio.sleep(0);active=current()
    result.update(active_orbs_bytes=active-installed,active_worker=module._worker is not None,
        active_tasks_with_main=len(asyncio.all_tasks()))
    module.auto_tick=False;worker=module._worker
    if worker is not None:worker.cancel();await asyncio.gather(worker,return_exceptions=True)
    clock.now+=301.;await module.tick();await asyncio.sleep(0);settled=current()
    result['expired']={'retained_bytes_above_install':settled-installed,'orbs':len(module._items),'cells':len(module._cells),
        'prepared':len(module._prepared),'reserved':module.reserved_count,'worker':module._worker is not None,
        'empty_map_shallow_bytes':{name:sys.getsizeof(getattr(module,name)) for name in ('_items','_cells','_viewers','_prepared','_merge_reserved','_pending_xp','_cooldowns')}}
    tracemalloc.stop()
    c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY);c.username='XPBench';c.uuid=offline_uuid(c.username)
    c.entity_id=server.next_entity_id();h=c.play;h.instance=world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5
    h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2;world.players.add(h.player)
    await server.events.emit(PlayerJoinEvent(h.player));samples=[]
    for _ in range(steps):
        clock.now+=.101;orb=(await module.award(world,7,h.player.position,velocity=(0.,0.,0.)))[0]
        started=time.perf_counter_ns();taken=await module.pickup(h.player,orb)
        samples.append((time.perf_counter_ns()-started)/1e6)
        if not taken:raise RuntimeError('benchmark pickup rejected')
    result['local_pickup_ms']={'samples':steps,'mean':statistics.mean(samples),'p95':sorted(samples)[min(steps-1,int(.95*steps))],
        'maximum':max(samples),'scope':'one native7XP share, canonical gain+collect/remove/HUD, mock writer; spawn outside timing, no socket/tracing/physics/wait'}
    await handle.aclose();result['after_close']={'orbs':len(module._items),'views':len(module._viewers),'pending_xp':len(module._pending_xp),
        'prepared':len(module._prepared),'worker':module._worker is not None}
    await c.play.on_close();await c.close();await server.shutdown();return result

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);parser.add_argument('--steps',type=int,default=100)
    args=parser.parse_args()
    if not 1<=args.count<=4096 or args.steps<1:parser.error('count1..4096 and positive steps required')
    print(json.dumps(asyncio.run(run(args.count,args.steps)),indent=2))
