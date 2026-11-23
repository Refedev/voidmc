"""Scoped optional-fire allocations. Never a process-RAM/player-capacity test."""
from pathlib import Path
import argparse,asyncio,gc,json,sys,tracemalloc
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver import Server,ServerConfig
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.fire import FireModule,_Burn
async def main(count):
    server=Server(ServerConfig(host='127.0.0.1',port=0));vitals=VitalsModule();server.install(vitals)
    gc.collect();tracemalloc.start();before=tracemalloc.get_traced_memory()[0]
    warm=server.install(FireModule(vitals,auto_tick=False));gc.collect()
    cold=tracemalloc.get_traced_memory()[0]-before;tracemalloc.stop();await warm.aclose()
    gc.collect();tracemalloc.start();before=tracemalloc.get_traced_memory()[0]
    fire=FireModule(vitals,auto_tick=False);server.install(fire)
    gc.collect();empty=tracemalloc.get_traced_memory()[0]-before;tracemalloc.stop()
    assert not fire._burning and not fire.queue.pending and fire.queue.worker is None
    gc.collect();tracemalloc.start();before=tracemalloc.get_traced_memory()[0]
    records=[_Burn(80) for _ in range(count)];retained=tracemalloc.get_traced_memory()[0]-before;tracemalloc.stop()
    print(json.dumps(dict(python=sys.version.split()[0],count=count,cold_fire_setup_bytes=cold,empty_policy_bytes=empty,
        initial_records_and_list_bytes=retained,record_object_size=sys.getsizeof(records[0]),
        scope='Imports/server/vitals before tracing; cold setup includes first fire data load, empty policy uses warmed data and includes its removable context/callbacks. Record measurement only initial records/list; actor/map/queue/active integers, network, RSS and capacity excluded.'),indent=2))
    await server.shutdown()
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--count',type=int,default=1000);args=p.parse_args()
    if not 1<=args.count<=100000:p.error('count must be1..100000')
    asyncio.run(main(args.count))
