"""Compile sparse default gear resistance and native damage tags."""
import argparse,hashlib,json
from pathlib import Path
from zipfile import ZipFile

def build(reference,jar):
    out=Path(__file__).resolve().parents[1]/'mcserver/data'
    sources=json.loads((out/'vitals.json').read_text(encoding='utf-8'))['sources']
    raw=(reference/'vitals-reference/item_components.json').read_bytes()
    items_raw=(reference/'items.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest()==sources['vitals-reference/item_components.json']
    assert hashlib.sha256(items_raw).hexdigest()==sources['items.json']
    digest=hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest=='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    components=json.loads(raw);records={}
    masks={'mainhand':1,'offhand':2,'hand':3,'feet':4,'legs':8,'chest':16,'head':32,'armor':60,'any':63}
    for row in json.loads(items_raw):
        mods=[]
        for mod in components[row['name']].get('minecraft:attribute_modifiers',()):
            if mod['type']!='minecraft:knockback_resistance':continue
            assert mod['operation']=='add_value'
            if mod.get('slot','any') in masks:mods.append([masks[mod.get('slot','any')],mod['amount']])
        if mods:records[row['id']]=mods
    with ZipFile(jar) as z:
        def tag(name):
            result=set()
            for value in json.loads(z.read('data/minecraft/tags/damage_type/'+name+'.json'))['values']:
                if value.startswith('#'):result.update(tag(value[1:].split(':',1)[-1]))
                else:result.add(value)
            return sorted(result)
        data=dict(version='26.1',protocol=775,jar_sha256=digest,components_sha256=hashlib.sha256(raw).hexdigest(),
                  damage_strength=0.4000000059604645,blocking_strength=.5,zero_direction_threshold=9.999999747378752e-6,
                  resistance=[0.,0.,1.],gear=records,no_knockback=tag('no_knockback'),projectiles=tag('is_projectile'))
    (out/'knockback.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    print('Compiled resistance for',len(records),'items;',len(data['no_knockback']),'no-knockback damage types')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('reference',type=Path);p.add_argument('jar',type=Path)
    args=p.parse_args();build(args.reference,args.jar)
