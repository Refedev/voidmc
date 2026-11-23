"""Optional inventory + survival state allocations, not RSS/player capacity.

Mock sessions preexist. Miners occupy separate ACK views: no viewer fan-out,
sockets, rendering, dropped items or generated chunk payloads in this workload.
"""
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
from mcserver import Server,ServerConfig,PlatformGenerator,PlayerJoinEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.protocol.state import State
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.survival import SurvivalModule


class Writer:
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


async def run(count):
    server=Server(ServerConfig(max_players=count,view_distance=2));clock=Clock()
    world=server.create_instance('benchmark',PlatformGenerator(radius=count*128+16),game_mode=0)
    connections=[]
    for i in range(count):
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Miner'+str(i);c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        h=c.play;h.instance=world;h.joined=True;h.x,h.y,h.z=i*128+.5,64.,.5;h.on_ground=True
        h.player.game_mode=0;h.tracker.update(i*8,0,2);h._confirmed_center=(i*8,0);h._confirmed_radius=2
        world.players.add(h.player);connections.append(c)
    tracemalloc.start();baseline=current()
    inventory=PlayerInventoryModule();provider=server.install(inventory);inventory_ready=current()
    for c in connections:await server.events.emit(PlayerJoinEvent(c.play.player))
    initial_sync=current();await asyncio.sleep(0);states=current()
    items=ItemEntitiesModule(inventory,auto_tick=False,physics=False,clock=clock);server.install(items)
    survival=SurvivalModule(inventory,items,max_miners=count,auto_tick=False,clock=clock);handle=server.install(survival)
    survival_ready=current();idle_tasks=len(asyncio.all_tasks())
    for i,c in enumerate(connections):await survival._start(c.play.player,inventory.inventories[c.play.player],(i*128+2,63,0))
    mining_ready=current();miners=len(survival.miners);heap=len(survival._heap)
    start_packets=sum(c.writer.packets for c in connections)
    # A real automatic worker should sleep on the next deadline and disappear
    # after the final cancellation. Timing measurements exclude tracing.
    tracemalloc.stop();survival.auto_tick=True
    for node in survival.miners.values():survival._schedule(node,node.due)
    active_tasks=len(asyncio.all_tasks());revision=tuple((n.stage,n.serial) for n in survival.miners.values())
    await asyncio.sleep(.05)
    idle_changed=revision!=tuple((n.stage,n.serial) for n in survival.miners.values())
    before=time.perf_counter()
    for node in tuple(survival.miners.values()):await survival._cancel(node)
    elapsed=(time.perf_counter()-before)*1000
    await asyncio.sleep(0);await asyncio.sleep(0)
    result={'python':platform.python_version(),'players':count,
        'measurement':'tracemalloc Python allocations, not RSS/capacity; existing Server/Connection/player objects and imports excluded; mock writers, non-overlapping views, no sockets/rendering/fan-out/drops; tracing disabled for cancellation timing',
        'inventory_setup_bytes':inventory_ready-baseline,'inventory_initial_sync_bytes':initial_sync-inventory_ready,
        'inventory_states_after_loop_bytes':states-inventory_ready,'transient_sync_release_bytes':initial_sync-states,
        'survival_items_setup_and_shared_data_bytes':survival_ready-states,
        'active_mining_state_bytes':mining_ready-survival_ready,'miners':miners,'heap_entries':heap,
        'item_name_table_loaded':inventory.data._names is not None,
        'tasks_idle':idle_tasks,'tasks_mining':active_tasks,'tasks_after_cancel':len(asyncio.all_tasks()),
        'stage_changed_during_50ms_before_first_deadline':idle_changed,
        'packets_during_mining':sum(c.writer.packets for c in connections)-start_packets,
        'cancel_all_ms':round(elapsed,3),'worker_after_cancel':survival._worker is not None,
        'miners_after_cancel':len(survival.miners),'heap_after_cancel':len(survival._heap),'completion_jobs_after_cancel':len(survival._jobs),
        'generated_chunk_cache_entries':len(world.cache),'modified_chunks':world.modified_chunk_count}
    await provider.aclose()
    result.update(inventories_after_close=len(inventory.inventories),survival_closed=handle._closed,
        action_guards_after_close=len(getattr(server,'_action_guards',())))
    for c in connections:await c.play.on_close();await c.close()
    await server.shutdown();print(json.dumps(result,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);args=parser.parse_args()
    if not 1<=args.count<=4096:parser.error('count must be 1..4096')
    asyncio.run(run(args.count))
