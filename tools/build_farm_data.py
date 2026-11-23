import argparse,hashlib,json,re,sys
from pathlib import Path
from zipfile import ZipFile

def build(jar,probe):
    root=Path(__file__).resolve().parents[1]
    digest=hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest=='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    text=probe.read_text(encoding='utf-8')
    assert 'jar '+digest in text
    sys.path.insert(0,str(root))
    from mcserver.game_data import game_data
    ids=game_data()
    species={}
    sources={}
    attributes={row[0]:tuple(map(float,row[1:])) for row in
                re.findall(r'animal minecraft:(\w+) ([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+)',text)}
    with ZipFile(jar) as archive:
        path='data/minecraft/pig_sound_variant/classic.json'
        raw=archive.read(path);sources[path]=hashlib.sha256(raw).hexdigest()
        sounds=json.loads(raw)
        for path in ('net/minecraft/world/entity/animal/Animal.class','net/minecraft/world/entity/AgeableMob.class',
                     'net/minecraft/world/entity/ai/goal/BreedGoal.class'):
            sources[path]=hashlib.sha256(archive.read(path)).hexdigest()
        for name in ('pig','cow','mooshroom','sheep','chicken'):
            tag=('cow' if name=='mooshroom' else name)+'_food'
            path='data/minecraft/tags/item/'+tag+'.json'
            raw=archive.read(path);sources[path]=hashlib.sha256(raw).hexdigest()
            values=json.loads(raw)['values']
            assert all(value.startswith('minecraft:') for value in values)
            species[name]=dict(food=[ids.item_id(value.removeprefix('minecraft:')) for value in values],
                               speed=attributes[name][0],health=attributes[name][1],
                               step=attributes[name][2],jump=attributes[name][3])
    rows=[[int(t),int(s)] for t,s in re.findall(r'feed (\d+) (\d+)',text)]
    assert len(rows)==12 and len(species)==5
    data=dict(version='26.1',protocol=775,jar_sha256=digest,species=species,
              love_ticks=600,breed_ticks=60,breed_distance=3.,search_radius=8.,
              cooldown_ticks=6000,heart_status=18,xp_min=1,xp_max=7,sources=sources,
              pig_eating={key:sounds[key+'_sounds']['eat_sound'] for key in ('adult','baby')},
              probe_sha256=hashlib.sha256((root/'tools/ExportFarmMath.java').read_bytes()).hexdigest(),
              output_sha256=hashlib.sha256(probe.read_bytes()).hexdigest(),
              scope='Food tags and movement attributes from jar. Animal/BreedGoal/AgeableMob constants inspected in pinned bytecode.')
    (root/'mcserver/data/farm_animals.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    (root/'tests/data/farm_native.json').write_text(json.dumps(dict(jar_sha256=digest,feeding=rows,
        attributes=attributes),indent=2)+'\n',encoding='utf-8')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('jar',type=Path);p.add_argument('probe',type=Path)
    args=p.parse_args();build(args.jar,args.probe)
