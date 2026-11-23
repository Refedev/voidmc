"""Compile the pinned 26.1 farm-animal loot tables into small runtime rows."""
from pathlib import Path
from zipfile import ZipFile
import argparse,hashlib,json,re

PIN='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'

def build(jar_path,output):
    root=Path(__file__).resolve().parents[1]
    assert hashlib.sha256(jar_path.read_bytes()).hexdigest()==PIN
    native=output.read_text(encoding='utf-8')
    assert 'jar '+PIN in native and 'baby false false' in native
    sources={}
    with ZipFile(jar_path) as jar:
        def read(path):
            raw=jar.read(path);sources[path]=hashlib.sha256(raw).hexdigest()
            return json.loads(raw)
        smelts=read('data/minecraft/tags/enchantment/smelts_loot.json')
        assert smelts['values']==['minecraft:fire_aspect']
        recipes={}
        for path in jar.namelist():
            if not path.startswith('data/minecraft/recipe/') or not path.endswith('.json'):continue
            recipe=json.loads(jar.read(path))
            if recipe.get('type')=='minecraft:smelting' and recipe.get('ingredient') in (
                    'minecraft:porkchop','minecraft:beef','minecraft:mutton','minecraft:chicken'):
                assert recipe['result'].keys()=={'id'}
                recipes[recipe['ingredient']]=recipe['result']['id']
                sources[path]=hashlib.sha256(jar.read(path)).hexdigest()
        assert len(recipes)==4
        species={}
        def entry(row):
            assert row['type']=='minecraft:item'
            name=row['name'];lo=hi=1;enchanted=False;cooked=None
            for function in row.get('functions',[]):
                kind=function['function']
                if kind=='minecraft:set_count':
                    assert function.keys()=={'add','count','function'} and function['add'] is False
                    count=function['count'];assert count['type']=='minecraft:uniform'
                    lo,hi=int(count['min']),int(count['max'])
                    assert float(lo)==count['min'] and float(hi)==count['max'] and 0<=lo<=hi<=3
                elif kind=='minecraft:enchanted_count_increase':
                    assert function==dict(count=dict(type='minecraft:uniform',min=0.,max=1.),
                                         enchantment='minecraft:looting',function=kind)
                    enchanted=True
                elif kind=='minecraft:furnace_smelt':
                    assert function['conditions']==[dict(condition='minecraft:any_of',terms=[
                        dict(condition='minecraft:entity_properties',entity='this',predicate=dict(flags=dict(is_on_fire=True))),
                        dict(condition='minecraft:entity_properties',entity='direct_attacker',predicate=dict(equipment=dict(
                            mainhand=dict(predicates={'minecraft:enchantments':[dict(enchantments='#minecraft:smelts_loot')]}))))])]
                    cooked=recipes[name].removeprefix('minecraft:')
                else:raise AssertionError(function)
            return [name.removeprefix('minecraft:'),cooked,lo,hi,enchanted]
        for name in ('pig','cow','mooshroom','sheep','chicken'):
            table=read('data/minecraft/loot_table/entities/'+name+'.json')
            assert table['type']=='minecraft:entity'
            rows=[]
            for pool in table['pools']:
                assert pool['rolls']==1 and pool['bonus_rolls']==0 and len(pool['entries'])==1
                row=pool['entries'][0]
                if row['type']=='minecraft:alternatives':
                    assert name=='sheep' and len(row['children'])==16
                    white=next(c for c in row['children'] if c['value']=='minecraft:entities/sheep/white')
                    assert white['conditions']==[dict(condition='minecraft:entity_properties',entity='this',predicate={
                        'components':{'minecraft:sheep/color':'white'},'type_specific':dict(type='minecraft:sheep',sheared=False)})]
                    wool=read('data/minecraft/loot_table/entities/sheep/white.json')
                    assert len(wool['pools'])==1 and wool['pools'][0]['rolls']==1
                    rows.extend(entry(item) for item in wool['pools'][0]['entries'])
                else:rows.append(entry(row))
            species[name]=rows
        for path in ('net/minecraft/world/entity/animal/Animal.class','net/minecraft/world/entity/LivingEntity.class',
                     'net/minecraft/world/level/storage/loot/providers/number/UniformGenerator.class',
                     'net/minecraft/world/level/storage/loot/functions/EnchantedCountIncreaseFunction.class'):
            sources[path]=hashlib.sha256(jar.read(path)).hexdigest()
    probe_hash=hashlib.sha256((root/'tools/ExportAnimalLootMath.java').read_bytes()).hexdigest()
    out_hash=hashlib.sha256(output.read_bytes()).hexdigest()
    fixture=dict(jar_sha256=PIN,probe_sha256=probe_hash,output_sha256=out_hash,
        xp=[list(map(int,row)) for row in re.findall(r'\bxp (\d+) (\d+)',native)],
        count=[list(map(int,row)) for row in re.findall(r'\bcount (\d+) (\d+) (\d+) (\d+)',native)],
        increase=[[int(level),int(unit),int(before),int(after),item] for level,unit,before,after,item in
                  re.findall(r'\bincrease (\d+) (\d+) (\d+) (\d+) minecraft:(\w+)',native)])
    assert len(fixture['xp'])==3 and len(fixture['count'])==8 and len(fixture['increase'])==60
    data=dict(version='26.1',protocol=775,jar_sha256=PIN,species=species,xp_min=1,xp_max=3,sources=sources,
              probe_sha256=probe_hash,output_sha256=out_hash,
              scope='Default adult pig/cow/mooshroom/chicken and white unsheared sheep. Native tables, real uniform and enchanted-count functions, controlled Animal XP. Not a complete native loot context/world.')
    (root/'mcserver/data/animal_loot.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    (root/'tests/data/animal_loot_native.json').write_text(json.dumps(fixture,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(species),'species and',len(fixture['increase']),'native enchanted-count samples')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('jar',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args();build(args.jar,args.output)
