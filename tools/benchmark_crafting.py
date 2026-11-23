"""Crafting state + bounded transactions, not RSS or actual player capacity."""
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
from mcserver.protocol.state import State
from mcserver.protocol.packets.gameplay import ContainerClick
from mcserver.protocol.packets.crafting import CraftRecipeRequest
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.crafting import CraftingModule


class Writer:
    def __init__(self):self.bytes=self.packets=0
    def get_extra_info(self,name):return ('127.0.0.1',25565)
    def write(self,data):self.bytes+=len(data);self.packets+=1
    async def drain(self):pass
    def close(self):pass
    async def wait_closed(self):pass


def current():gc.collect();return tracemalloc.get_traced_memory()[0]


async def run(count,steps):
    server=Server(ServerConfig(max_players=count,view_distance=2));world=server.create_instance('benchmark',PlatformGenerator(radius=16),game_mode=0)
    connections=[]
    for i in range(count):
        c=Connection(server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username='Craft'+str(i);c.uuid=offline_uuid(c.username);c.entity_id=server.next_entity_id()
        h=c.play;h.instance=world;h.joined=True;h.x,h.y,h.z=.5,64.,.5;h.on_ground=True;h.player.game_mode=0
        h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        world.players.add(h.player);connections.append(c)
    inventory=PlayerInventoryModule();provider=server.install(inventory)
    for c in connections:await inventory.join(PlayerJoinEvent(c.play.player));c.writer.bytes=c.writer.packets=0
    await asyncio.sleep(0);tracemalloc.start();baseline=current()
    crafting=CraftingModule(inventory,max_screens=count);handle=server.install(crafting);setup=current()
    for c in connections:await crafting.on_join(PlayerJoinEvent(c.play.player))
    initial=current();await asyncio.sleep(0);after_loop=current()
    idle_tasks=len(asyncio.all_tasks());idle_packets=sum(c.writer.packets for c in connections)
    await asyncio.sleep(.05);idle_writes=sum(c.writer.packets for c in connections)-idle_packets
    for c in connections:
        if not await crafting.open(c.play.player):raise RuntimeError('benchmark screen rejected')
    screens=current();names_loaded=crafting.recipes.names is not None
    state={'sessions':len(crafting._sessions),'screen_claims':len(inventory._screens),'live_ui_locks':len(crafting._locks),
        'world_watchers':len(crafting._watchers),'book_settings_records':len(crafting._settings)}
    tracemalloc.stop();recipe=crafting.recipes.by_name('oak_planks');log=inventory.item('oak_log',64)
    samples=[]
    for i in range(steps):
        player=connections[i].play.player;session=crafting._sessions[player]
        started=time.perf_counter_ns()
        await inventory.set_item(player,9,log)
        await crafting._autofill(player,session,CraftRecipeRequest(session.window,recipe.index,True))
        await crafting._click(player,session,ContainerClick(session.window,session.state,0,0,1))
        samples.append((time.perf_counter_ns()-started)/1e6)
        total=sum(item.count for item in inventory.inventories[player].slots[9:45] if item and item.item_id==recipe.result.item_id)
        if total!=256 or any(session.grid):raise RuntimeError('benchmark craft result mismatch')
    result={'python':platform.python_version(),'players':count,'steps':steps,
        'measurement':'tracemalloc Python allocations, not RSS/capacity; imports and existing Server/Connection/Player/inventory objects excluded; mock writers, no compression/sockets/visibility/terrain/rendering; no item service; timing tracing disabled; IO/transport counter allocations included',
        'crafting_setup_and_cold_shared_data_bytes':setup-baseline,'initial_book_sync_bytes':initial-setup,
        'post_loop_book_sync_bytes':after_loop-setup,'transient_sync_release_bytes':initial-after_loop,
        'open_workbench_and_menu_state_bytes':screens-after_loop,'recipe_names_loaded_at_snapshot':names_loaded,
        'tasks_idle':idle_tasks,'idle_packets_in_50ms':idle_writes,'tasks_with_screens':len(asyncio.all_tasks()),
        'recipe_count':crafting.recipes.metadata['recipes'],'state_with_screens':state,
        'grant_autofill_64_shift_crafts_mean_ms':round(statistics.mean(samples),3),
        'grant_autofill_64_shift_crafts_p95_ms':round(sorted(samples)[max(0,int(steps*.95)-1)],3),
        'grant_autofill_64_shift_crafts_max_ms':round(max(samples),3),
        'packets_before_close':sum(c.writer.packets for c in connections),'wire_bytes_before_close':sum(c.writer.bytes for c in connections)}
    await handle.aclose();await asyncio.sleep(0)
    result.update(sessions_after_close=len(crafting._sessions),locks_after_close=len(crafting._locks),
        writers_after_close=len(crafting._sending),book_writers_after_close=len(crafting._book_writers),
        watchers_after_close=len(crafting._watchers),pending_returns_after_close=len(inventory._returns),
        active_screen_owners_after_close=sum(s.owner is not None for s in inventory._screens.values()),
        historical_screen_counter_records=len(inventory._screens),tasks_after_close=len(asyncio.all_tasks()))
    for c in connections:await c.play.on_close();await c.close()
    await provider.aclose();await server.shutdown();result['screen_counters_after_disconnect']=len(inventory._screens)
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000);parser.add_argument('--steps',type=int,default=100);args=parser.parse_args()
    if not 1<=args.count<=4096 or not 1<=args.steps<=args.count:parser.error('count must be 1..4096 and steps must be 1..count')
    asyncio.run(run(args.count,args.steps))
