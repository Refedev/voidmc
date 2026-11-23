from pathlib import Path
from zipfile import ZipFile
import argparse,hashlib,json,re,sys
PIN='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'

def build(jar,output):
    root=Path(__file__).resolve().parents[1];text=output.read_text(encoding='utf-8')
    assert hashlib.sha256(jar.read_bytes()).hexdigest()==PIN and 'jar '+PIN in text
    sys.path.insert(0,str(root));from mcserver.game_data import game_data
    ids=game_data();sources={}
    colors=sorted((int(i),name) for i,name in re.findall(r'\bcolor (\d+) (\w+)',text))
    assert [i for i,_ in colors]==list(range(16))
    with ZipFile(jar) as archive:
        def read(path):
            raw=archive.read(path);sources[path]=hashlib.sha256(raw).hexdigest();return json.loads(raw)
        rows=[]
        for i,name in colors:
            path='data/minecraft/loot_table/shearing/sheep/'+name+'.json'
            table=read(path);assert table['type']=='minecraft:shearing' and len(table['pools'])==1
            pool=table['pools'][0]
            assert pool['rolls']==dict(type='minecraft:uniform',min=1.,max=3.) and pool['bonus_rolls']==0
            assert pool['entries']==[dict(type='minecraft:item',name='minecraft:'+name+'_wool')]
            death=read('data/minecraft/loot_table/entities/sheep/'+name+'.json')
            assert death['pools'][0]['entries']==pool['entries']
            rows.append(dict(name=name,wool=name+'_wool',item=ids.item_id(name+'_wool')))
        for path in ('net/minecraft/world/entity/animal/sheep/Sheep.class','net/minecraft/world/entity/animal/cow/AbstractCow.class',
                     'net/minecraft/world/entity/animal/cow/MushroomCow.class','net/minecraft/world/item/ItemUtils.class',
                     'net/minecraft/world/entity/monster/zombie/Zombie.class','net/minecraft/world/entity/monster/Monster.class'):
            sources[path]=hashlib.sha256(archive.read(path)).hexdigest()
    key,serializer=map(int,re.search(r'\bwool_key (\d+) (\d+)',text).groups())
    maximum=int(re.search(r'\bshears_damage (\d+)',text)[1])
    assert maximum==ids.item_info(ids.item_id('shears'))[0]
    categories=list(map(int,re.search(r'\bcategory (\d+) (\d+)',text).groups()))
    data=dict(version='26.1',protocol=775,jar_sha256=PIN,wool_key=key,byte_serializer=serializer,colors=rows,
        items={name:ids.item_id(name) for name in ('bucket','milk_bucket','bowl','mushroom_stew','shears')},
        shears_damage=maximum,shear_min=1,shear_max=3,sounds=dict(milk='minecraft:entity.cow.milk',
        stew='minecraft:entity.mooshroom.milk',shear='minecraft:entity.sheep.shear'),categories=categories,sources=sources,
        probe_sha256=hashlib.sha256((root/'tools/ExportAnimalProducts.java').read_bytes()).hexdigest(),
        output_sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    assert all('sound '+sound in text for sound in data['sounds'].values())
    boolean=lambda s:s=='true'
    filled=[[boolean(c),int(n),boolean(owned),boolean(room),item,int(result),int(left),int(added),int(dropped)]
        for c,n,owned,room,item,result,left,added,dropped in re.findall(
            r'\bfilled (true|false) (\d+) (true|false) (true|false) minecraft:(\w+) (\d+) (\d+) (\d+) (\d+)',text)]
    sheep=[[int(color),boolean(shorn),boolean(baby),int(after),boolean(is_shorn),boolean(ready)]
        for color,shorn,baby,after,is_shorn,ready in re.findall(r'\bsheep (\d+) (true|false) (true|false) (\d+) (true|false) (true|false)',text)]
    xp=[[boolean(b),int(n),boolean(allowed)] for b,n,allowed in re.findall(r'\bzombie_xp (true|false) (\d+) (true|false)',text)]
    assert len(filled)==16 and len(sheep)==64 and xp==[[False,5,True],[True,12,True]]
    fixture=dict(jar_sha256=PIN,filled=filled,sheep=sheep,zombie_xp=xp,probe_sha256=data['probe_sha256'],output_sha256=data['output_sha256'])
    (root/'mcserver/data/animal_products.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    (root/'tests/data/animal_products_native.json').write_text(json.dumps(fixture,indent=2)+'\n',encoding='utf-8')
    print('Compiled16colors,64native sheep states,16filled cases and2zombie XP results')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('jar',type=Path);p.add_argument('output',type=Path)
    args=p.parse_args();build(args.jar,args.output)
