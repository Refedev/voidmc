"""Compile pinned native common melee defaults; stdlib, development only."""
from pathlib import Path
from zipfile import ZipFile
import argparse,hashlib,json

def build(jar,reference):
    digest=hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest=='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    out=Path(__file__).resolve().parents[1]/'mcserver/data'
    sources=json.loads((out/'vitals.json').read_text())['sources'];protocol=(reference/'protocol.json').read_bytes()
    assert hashlib.sha256(protocol).hexdigest()==sources['protocol.json']
    schema=json.loads(protocol)['play']['toServer']['types'];mapping=schema['packet'][1][0]['type'][1]['mappings']
    assert mapping['0x2a']=='entity_action'
    resources={}
    with ZipFile(jar) as z:
        sounds=z.read('net/minecraft/sounds/SoundEvents.class')
        assert all(('entity.player.attack.'+name).encode() in sounds for name in ('crit','strong','weak','knockback','nodamage'))
        def read(name):
            raw=z.read(name);resources[name]=hashlib.sha256(raw).hexdigest();return json.loads(raw)
        def tag(kind,name,seen=()):
            if name in seen:raise ValueError('cyclic native tag')
            values=read('data/minecraft/tags/'+kind+'/'+name+'.json')['values'];result=set()
            for value in values:
                if value.startswith('#'):result.update(tag(kind,value.split(':')[-1],(*seen,name)))
                else:result.add(value.split(':')[-1])
            return sorted(result)
        ench={}
        for name in ('sharpness','smite','knockback'):
            raw=read('data/minecraft/enchantment/'+name+'.json')
            key='minecraft:knockback' if name=='knockback' else 'minecraft:damage'
            effect,=raw['effects'][key]
            assert effect['effect']['type']=='minecraft:add'
            linear=effect['effect']['value'];assert linear['type']=='minecraft:linear'
            ench[name]={'maximum':raw['max_level'],'base':linear['base'],'per_level':linear['per_level_above_first']}
        data=dict(version='26.1',protocol=775,jar_sha256=digest,protocol_sha256=sources['protocol.json'],
                  enchantments=ench,smite_types=tag('entity_type','sensitive_to_smite'),
                  climbable=tag('block','climbable'),glide_through=tag('block','can_glide_through'),
                  sprint_actions={'start':1,'stop':2},critical_animation=4,enchanted_animation=5,
                  critical_multiplier=1.5,strong_threshold=0.8999999761581421,partial_tick=.5,
                  base_scale=.20000000298023224,charge_scale=.800000011920929,sprint_knockback=.5,
                  resources=resources)
    (out/'melee.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    print('Compiled native melee defaults;',len(data['smite_types']),'Smite targets;',len(resources),'resource hashes')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('jar',type=Path);parser.add_argument('reference',type=Path)
    args=parser.parse_args();build(args.jar,args.reference)
