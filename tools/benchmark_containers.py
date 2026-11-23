"""Bounded container allocation/click benchmark. Mock writers, not capacity."""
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
from mcserver import Server,ServerConfig,PlayerJoinEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.creative import CreativeModule
from mcserver.modules.containers import ContainerModule
from mcserver.protocol.packets.gameplay import ItemStack,ContainerClick
from mcserver.protocol.state import State


class Writer:
    __slots__=('bytes','packets')
    def __init__(self):self.bytes=self.packets=0
    def get_extra_info(self,name):return ('127.0.0.1',25565)
    def write(self,data):self.bytes+=len(data);self.packets+=1
    async def drain(self):pass
    def close(self):pass
    async def wait_closed(self):pass


def current():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def run(count,viewers,steps,block_access=False):
    server=Server(ServerConfig(max_players=viewers))
    world=server.create_instance('empty')
    provider=CreativeModule(rules=False);server.install(provider)
    connections=[]
    for index in range(viewers):
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Bench'+str(index);c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        c.play.instance=world;c.play.joined=True
        world.players.add(c.play.player);connections.append(c)
        await provider.join(PlayerJoinEvent(c.play.player))
    tracemalloc.start();baseline=current()
    module=ContainerModule(provider,max_containers=count,block_access=block_access);handle=server.install(module)
    installed=current();containers=[module.create(3) for _ in range(count)];stored=current()
    for c in connections:await module.open(c.play.player,containers[0])
    opened=current();tracemalloc.stop()
    await module.set_item(containers[0],0,ItemStack(1,64))
    for c in connections:c.writer.bytes=c.writer.packets=0
    tasks_before=len(asyncio.all_tasks());samples=[]
    for _ in range(steps):
        session=module._sessions[connections[0].play.player]
        start=time.perf_counter_ns()
        await module._click(session,ContainerClick(session.window,session.state,0,0,0))
        samples.append((time.perf_counter_ns()-start)/1e6)
    tasks_after=len(asyncio.all_tasks())
    packets=sum(c.writer.packets for c in connections);wire_bytes=sum(c.writer.bytes for c in connections)
    for c in connections:await module.close_player(c.play.player)
    out={'python':platform.python_version(),'measurement':'mock discard writers, no sockets/rendering; tracemalloc retained Python allocations, not RSS or player capacity',
         'containers':count,'viewers':viewers,'steps':steps,'block_access':block_access,
         'install_and_shared_metadata_bytes':installed-baseline,'empty_containers_bytes':stored-installed,
         'active_sessions_bytes':opened-stored,'mean_click_ms':round(statistics.mean(samples),3),
         'p95_click_ms':round(sorted(samples)[max(0,int(len(samples)*.95)-1)],3),
         'wire_packets':packets,'wire_bytes':wire_bytes,
         'tasks_before':tasks_before,'tasks_after':tasks_after,
         'watchers_after_close':len(module._watchers),'sessions_after_close':len(module._sessions)}
    await handle.aclose()
    out['provider_cleanup_entries_after_remove']=len(provider._context._async_cleanups)
    for c in connections:await c.play.on_close();await c.close()
    await server.shutdown()
    print(json.dumps(out,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--count',type=int,default=1000)
    parser.add_argument('--viewers',type=int,default=20)
    parser.add_argument('--steps',type=int,default=100)
    parser.add_argument('--block-access',action='store_true')
    args=parser.parse_args()
    if not 1<=args.count<=4096 or not 1<=args.viewers<=1000 or not 1<=args.steps<=1000:
        parser.error('count 1..4096, viewers 1..1000, steps 1..1000 required')
    asyncio.run(run(args.count,args.viewers,args.steps,args.block_access))
