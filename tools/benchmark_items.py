"""Item store/simulation/replication microbenchmark, not real-player capacity."""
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
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.protocol.packets.gameplay import ItemStack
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


async def run(count,viewers,steps,moving):
    server=Server(ServerConfig(max_players=max(1,viewers),view_distance=8))
    world=server.create_instance('platform',PlatformGenerator(radius=128))
    provider=CreativeModule(rules=False);server.install(provider)
    connections=[]
    for i in range(viewers):
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Bench'+str(i);c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        h=c.play;h.instance=world;h.joined=True;h.x,h.y,h.z=.5,64.,.5
        h.tracker.update(0,0,8);h._confirmed_center=(0,0);h._confirmed_radius=8
        world.players.add(h.player);connections.append(c)
        await provider.join(PlayerJoinEvent(h.player))
    clock=Clock();tracemalloc.start();baseline=current()
    module=ItemEntitiesModule(provider,max_items=count,auto_tick=False,physics=moving,clock=clock)
    handle=server.install(module);installed=current()
    for start in range(0,count,128):
        specs=tuple((ItemStack(1,64),((i%32)*2+.5,66. if moving else 64.,(i//32)*2+.5),(.05,0.,0.) if moving else (0.,0.,0.))
                    for i in range(start,min(count,start+128)))
        with module.reserve(world,specs,pickup_delay=600,lifetime=1200) as batch:batch.commit()
        del specs,batch
    stored=current();await module.refresh();seen=current();tracemalloc.stop()
    visible=sum(len(v.seen) for v in module._viewers.values())
    for c in connections:c.writer.bytes=c.writer.packets=0
    tasks_before=len(asyncio.all_tasks());samples=[]
    for _ in range(steps):
        clock.now+=.05;start=time.perf_counter_ns();await module.tick()
        samples.append((time.perf_counter_ns()-start)/1e6)
    packets=sum(c.writer.packets for c in connections);wire_bytes=sum(c.writer.bytes for c in connections)
    out={'python':platform.python_version(),'measurement':'mock writers and manual frame calls; no sockets/rendering; tracemalloc retained Python allocations, not RSS or player capacity',
         'items':count,'viewers':viewers,'max_visible_per_viewer':module.max_visible,'visible_links':visible,
         'moving':moving,'frame_calls':steps,'setup_and_shared_data_bytes':installed-baseline,
         'item_store_bytes':stored-installed,'viewer_state_bytes':seen-stored,
         'mean_frame_ms':round(statistics.mean(samples),3),'p95_frame_ms':round(sorted(samples)[max(0,int(len(samples)*.95)-1)],3),
         'max_frame_ms':round(max(samples),3),'wire_packets':packets,'wire_bytes':wire_bytes,
         'moving_items_after':len(module._moving),'items_after':len(module.items),
         'tasks_before':tasks_before,'tasks_after':len(asyncio.all_tasks())}
    await handle.aclose()
    out.update({'items_after_close':len(module.items),'cells_after_close':len(module._cells),
                'viewers_after_close':len(module._viewers),'watchers_after_close':len(module._watchers),
                'provider_cleanup_entries_after_remove':len(provider._context._async_cleanups)})
    # Separately prove the real worker starts only while an entity is alive.
    automatic=ItemEntitiesModule(provider,physics=False,lifetime=.05)
    auto_handle=server.install(automatic)
    await automatic.spawn(world,ItemStack(1,64),(3.,64.,3.),pickup_delay=20)
    worker=automatic._worker;out['automatic_worker_started']=worker is not None
    if worker is not None:await asyncio.wait_for(asyncio.shield(worker),3)
    out['automatic_worker_stopped']=automatic._worker is None and automatic._timer is None
    await auto_handle.aclose()
    for c in connections:await c.play.on_close();await c.close()
    await server.shutdown()
    print(json.dumps(out,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000)
    parser.add_argument('--viewers',type=int,default=20);parser.add_argument('--steps',type=int,default=100)
    parser.add_argument('--moving',action='store_true');args=parser.parse_args()
    if not 1<=args.count<=4096 or not 0<=args.viewers<=1000 or not 1<=args.steps<=1000:
        parser.error('count 1..4096, viewers 0..1000, steps 1..1000 required')
    asyncio.run(run(args.count,args.viewers,args.steps,args.moving))
