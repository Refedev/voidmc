"""Compile default 26.1 armor components/tags from pinned native resources."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

JAR_SHA256='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'

def build(reference,jar):
    out=Path(__file__).resolve().parents[1]/'mcserver/data'
    sources=json.loads((out/'vitals.json').read_text(encoding='utf-8'))['sources']
    raw=(reference/'vitals-reference/item_components.json').read_bytes()
    items_raw=(reference/'items.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest()==sources['vitals-reference/item_components.json']
    assert hashlib.sha256(items_raw).hexdigest()==sources['items.json']
    assert hashlib.sha256(jar.read_bytes()).hexdigest()==JAR_SHA256
    components,items=json.loads(raw),json.loads(items_raw)
    with ZipFile(jar) as z:
        def tag(kind,name):
            values=json.loads(z.read('data/minecraft/tags/'+kind+'/'+name+'.json'))['values']
            result=set()
            for value in values:
                if value.startswith('#'):result.update(tag(kind,value[1:].split(':',1)[-1]))
                else:result.add(value)
            return sorted(result)
        armor=tag('item','enchantable/armor')
        flags=bytearray(max(row['id'] for row in items)+1)
        resistant={}
        for row in items:
            c=components[row['name']];equip=c.get('minecraft:equippable')
            flags[row['id']]=(int(bool(equip and equip.get('damage_on_hurt',True) and c.get('minecraft:max_damage')))
                              | (2 if 'minecraft:'+row['name'] in armor else 0))
            if c.get('minecraft:damage_resistant'):
                types=c['minecraft:damage_resistant']['types']
                assert isinstance(types,str) and types.startswith('#minecraft:')
                resistant[str(row['id'])]=tag('damage_type',types[11:])
        resource=z.read('data/minecraft/enchantment/unbreaking.json')
        rule=json.loads(resource)['effects']['minecraft:item_damage'][0]
        assert rule['requirements']['predicate']['items']=='#minecraft:enchantable/armor'
        assert rule['effect']=={'type':'minecraft:remove_binomial','chance':{
            'type':'minecraft:fraction','denominator':{'type':'minecraft:linear','base':10.,'per_level_above_first':5.},
            'numerator':{'type':'minecraft:linear','base':2.,'per_level_above_first':2.}}}
        record=dict(version='26.1',protocol=775,jar_sha256=JAR_SHA256,
                    components_sha256=hashlib.sha256(raw).hexdigest(),
                    unbreaking_sha256=hashlib.sha256(resource).hexdigest(),
                    bypasses_armor=tag('damage_type','bypasses_armor'),
                    damages_helmet=tag('damage_type','damages_helmet'),
                    is_fire=tag('damage_type','is_fire'),damage_resistant=resistant,
                    break_status={'5':49,'6':50,'7':51,'8':52})
    (out/'armor_flags.bin').write_bytes(flags)
    (out/'armor.json').write_text(json.dumps(record,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(flags),'armor flag bytes;',sum(bool(v&1) for v in flags),'hurt-eligible items')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('reference',type=Path);p.add_argument('jar',type=Path)
    args=p.parse_args();build(args.reference,args.jar)
