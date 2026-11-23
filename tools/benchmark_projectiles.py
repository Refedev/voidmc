"""Initial record allocations only; excludes modules, simulation, sockets and RSS."""
import argparse,gc,itertools,json,sys,tracemalloc
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver.modules.arrows import Arrow
from mcserver.modules.player_motion import _Motion
from mcserver.world.arrow_physics import bow_data
from mcserver.protocol.packets.gameplay import ItemStack

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--count',type=int,default=1000)
    args=parser.parse_args()
    if not 1<=args.count<=4096:parser.error('count must be 1..4096')
    world=object();data=bow_data();zero=(0.,0.,0.)
    player=SimpleNamespace(instance=world,position=(0.,64.,0.),movement_epoch=0)
    module=SimpleNamespace(server=SimpleNamespace(next_entity_id=itertools.count(1).__next__))
    stack,weapon=ItemStack(data['arrow_item']),ItemStack(data['bow_item'])
    def arrow():return Arrow(module,world,(0.,65.,0.),zero,0,stack,weapon,2.,0,False,'allowed',0.)
    arrow()  # Warm optional UUID implementation before tracing.
    results={}
    for name,make in (('motion_records',lambda:_Motion(player)),('arrow_records',arrow)):
        gc.collect();tracemalloc.start();before=tracemalloc.get_traced_memory()[0]
        records=[make() for _ in range(args.count)]
        retained,peak=tracemalloc.get_traced_memory()
        results[name]={'retained_bytes':retained-before,'peak_bytes':peak-before,
                       'record_size':sys.getsizeof(records[0]),'records':len(records)}
        if name=='motion_records':results[name]['shared_initial_known_vector']=all(r.known is records[0].known for r in records)
        tracemalloc.stop();del records
    print(json.dumps({'python':sys.version.split()[0],'scope':'Initial records and retaining list only; shared inputs/imports/modules/active flight/network/RSS/capacity excluded',**results},indent=2))

if __name__=='__main__':main()
