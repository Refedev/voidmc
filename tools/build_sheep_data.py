from pathlib import Path
from zipfile import ZipFile
import argparse,hashlib,json,re
PIN='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'

def build(jar,output):
    root=Path(__file__).resolve().parents[1];text=output.read_text(encoding='utf-8')
    assert hashlib.sha256(jar.read_bytes()).hexdigest()==PIN and 'jar '+PIN in text
    boolean=lambda s:s=='true'
    traces=[[boolean(b),int(mode),boolean(grief),int(start),int(ate),int(zero),int(writes),boolean(shorn),int(age),int(bound)]
        for b,mode,grief,start,ate,zero,writes,shorn,age,bound in re.findall(
            r'\btrace (true|false) (\d+) (true|false) (-?\d+) (-?\d+) (-?\d+) (\d+) (true|false) (-?\d+) (\d+)',text)]
    dyes=[[int(c),boolean(s),boolean(b),boolean(creative),boolean(accepted),int(count),int(after),int(sounds),boolean(excluded)]
        for c,s,b,creative,accepted,count,after,sounds,excluded in re.findall(
            r'\bdye (\d+) (true|false) (true|false) (true|false) (true|false) (\d+) (\d+) (\d+) (true|false)',text)]
    assert len(traces)==16 and len(dyes)==128
    assert all(row[3:6]==[0,34,38] for row in traces if row[1])
    bounds={str(b):bound for b,mode,g,start,ate,zero,w,shorn,age,bound in traces}
    assert bounds=={'False':500,'True':25}
    edible=sorted(map(int,re.findall(r'\bedible (\d+)',text)))
    items={i:int(c) for i,c in re.findall(r'\bdye_item (\d+) (\d+)',text)}
    grass=list(map(int,re.findall(r'\bgrass_state (\d+)',text)))
    default,dirt=map(int,re.search(r'\bgrass (\d+) (\d+)',text).groups())
    assert len(edible)==4 and len(items)==16 and len(grass)==2
    sources={}
    with ZipFile(jar) as archive:
        for name in ('net/minecraft/world/entity/ai/goal/EatBlockGoal.class','net/minecraft/world/entity/ai/goal/Goal.class',
            'net/minecraft/world/entity/ai/goal/GoalSelector.class','net/minecraft/world/entity/Mob.class',
            'net/minecraft/world/entity/player/Player.class','net/minecraft/world/entity/animal/sheep/Sheep.class',
            'net/minecraft/world/item/DyeItem.class','data/minecraft/tags/block/edible_for_sheep.json'):
            sources[name]=hashlib.sha256(archive.read(name)).hexdigest()
    data=dict(version='26.1',protocol=775,jar_sha256=PIN,edible=edible,grass=grass,grass_default=default,dirt=dirt,
        dyes=items,dye_sound=re.search(r'\bdye_sound (\S+)',text)[1],adult_bound=500,baby_bound=25,
        ai_step=.1,consume_seconds=34/20,cycle_seconds=40/20,status=10,growth_seconds=60,sources=sources,
        probe_sha256=hashlib.sha256((root/'tools/ExportSheepGrazing.java').read_bytes()).hexdigest(),
        output_sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    fixture=dict(jar_sha256=PIN,traces=traces,dyes=dyes,probe_sha256=data['probe_sha256'],output_sha256=data['output_sha256'])
    (root/'mcserver/data/sheep.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    (root/'tests/data/sheep_native.json').write_text(json.dumps(fixture,indent=2)+'\n',encoding='utf-8')
    print('Compiled16native goal traces,128dye cases,4edible states and16dyes')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('jar',type=Path);p.add_argument('output',type=Path);args=p.parse_args();build(args.jar,args.output)
