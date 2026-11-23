"""Same-workload terrain timing; no player-capacity claims. Standard library only."""
import argparse
import gc
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import zlib

BIOME_POINTS=((-2048,-2048),(-1984,-2048),(-1856,-2048),(-1600,-2048),
    (-1408,-2048),(-1152,-2048),(-640,-2048),(-576,-2048),(256,-2048),(-1536,-1984))


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--count',type=int,default=64)
    ap.add_argument('--seed',type=int,default=42)
    ap.add_argument('--project-root',type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument('--layout',choices=('strip','biomes'),default='strip')
    a=ap.parse_args()
    if not 1<=a.count<=10000: ap.error('count must be 1..10000')
    sys.path.insert(0,str(a.project_root.resolve()))
    from mcserver import Server, LandscapeGenerator
    s=Server(); g=LandscapeGenerator(a.seed); i=s.create_instance('terrain',g)
    gen=[]; encode=[]; compress=[]; sizes=[]
    gc.collect()
    for index in range(a.count):
        cx,cz=index%16-8,index//16-2
        if a.layout=='biomes':
            x,z=BIOME_POINTS[index%len(BIOME_POINTS)];offset=index//len(BIOME_POINTS)
            cx,cz=x//16+offset%5-2,z//16+offset//5-2
        begin=time.perf_counter_ns(); chunk=g.generate(cx,cz,i.encoder); end_gen=time.perf_counter_ns()
        data=i.encoder.encode_chunk(chunk); end_encode=time.perf_counter_ns()
        compressed=zlib.compress(data,1); end=time.perf_counter_ns()
        gen.append((end_gen-begin)/1e6); encode.append((end_encode-end_gen)/1e6); compress.append((end-end_encode)/1e6)
        sizes.append(len(data))
    def summary(values):
        return {k:round(v,3) for k,v in {'mean_ms':statistics.mean(values),'median_ms':statistics.median(values),'p95_ms':sorted(values)[max(0,int(len(values)*.95)-1)],'max_ms':max(values)}.items()}
    print(json.dumps({'python':platform.python_version(),'platform':platform.platform(),'seed':a.seed,'count':a.count,
        'layout':a.layout,'project_root':str(a.project_root.resolve()),
        'measurement':'sequential generation without Instance cache, then section encoding and zlib level 1; generator bounded sampler cache may warm; not network throughput or player capacity',
        'generation':summary(gen),'encoding':summary(encode),'compression':summary(compress),'mean_section_bytes':round(statistics.mean(sizes))},indent=2))


if __name__=='__main__': main()
