"""Same-workload terrain timing; no player-capacity claims. Standard library only."""
import argparse
import gc
import hashlib
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import zlib

BIOME_POINTS=((-2048,-2048),(-1984,-2048),(-1856,-2048),(-1600,-2048),
    (-1408,-2048),(-1152,-2048),(-640,-2048),(-576,-2048),(256,-2048),(-1536,-1984))
COAST_POINTS=((-832,-2048),(-1152,-2048),(-256,-2048),(48,-48))
NETHER_POINTS=((0,0),(-48,0),(48,0),(-64,-64),(-112,0),(176,-96),(336,-464),(112,112))
END_POINTS=((0,0),(96,0),(-32,-32),(160,0),(320,32),(336,48),(-320,-336),(224,224))


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--count',type=int,default=64)
    ap.add_argument('--seed',type=int,default=42)
    ap.add_argument('--project-root',type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument('--layout',choices=('strip','biomes','coasts'),default='strip')
    ap.add_argument('--dimension',choices=('overworld','nether','end'),default='overworld')
    ap.add_argument('--digest',action='store_true',help='Hash length-prefixed section data outside timed stages')
    a=ap.parse_args()
    if not 1<=a.count<=10000: ap.error('count must be 1..10000')
    if a.layout == 'coasts' and a.dimension != 'overworld':
        ap.error('coasts requires the overworld')
    sys.path.insert(0,str(a.project_root.resolve()))
    from mcserver import Server, LandscapeGenerator, NetherGenerator, EndGenerator
    s=Server()
    if a.dimension=='nether':
        g=NetherGenerator(a.seed)
        i=s.create_instance('terrain',g,dimension='minecraft:the_nether',biome='minecraft:nether_wastes')
        points=NETHER_POINTS
    elif a.dimension=='end':
        g=EndGenerator(a.seed)
        i=s.create_instance('terrain',g,dimension='minecraft:the_end',biome='minecraft:the_end')
        points=END_POINTS
    else:
        g=LandscapeGenerator(a.seed); i=s.create_instance('terrain',g)
        points=COAST_POINTS if a.layout=='coasts' else BIOME_POINTS
    digest=hashlib.sha256() if a.digest else None
    gen=[]; encode=[]; compress=[]; sizes=[]
    gc.collect()
    for index in range(a.count):
        cx,cz=index%16-8,index//16-2
        if a.layout=='coasts':
            x,z=points[(index//25)%len(points)]
            # Consecutive 5x5 areas. More than 100 chunks continues south.
            cx,cz=x//16+index%5-2,z//16+index%25//5-2+(index//100)*5
        elif a.layout=='biomes':
            x,z=points[index%len(points)];offset=index//len(points)
            cx,cz=x//16+offset%5-2,z//16+offset//5-2
        begin=time.perf_counter_ns(); chunk=g.generate(cx,cz,i.encoder); end_gen=time.perf_counter_ns()
        data=i.encoder.encode_chunk(chunk); end_encode=time.perf_counter_ns()
        compressed=zlib.compress(data,1); end=time.perf_counter_ns()
        gen.append((end_gen-begin)/1e6); encode.append((end_encode-end_gen)/1e6); compress.append((end-end_encode)/1e6)
        sizes.append(len(data))
        if digest is not None:
            digest.update(len(data).to_bytes(4,'big'))
            digest.update(data)
    def summary(values):
        return {k:round(v,3) for k,v in {'mean_ms':statistics.mean(values),'median_ms':statistics.median(values),'p95_ms':sorted(values)[max(0,int(len(values)*.95)-1)],'max_ms':max(values)}.items()}
    result={'python':platform.python_version(),'platform':platform.platform(),'seed':a.seed,'count':a.count,
        'layout':a.layout,'dimension':a.dimension,'project_root':str(a.project_root.resolve()),
        'measurement':'sequential generation without Instance cache, then section encoding and zlib level 1; generator bounded sampler cache may warm; not network throughput or player capacity',
        'generation':summary(gen),'encoding':summary(encode),'compression':summary(compress),'mean_section_bytes':round(statistics.mean(sizes))}
    if digest is not None:
        result['section_sha256']=digest.hexdigest()
    print(json.dumps(result,indent=2))


if __name__=='__main__': main()
