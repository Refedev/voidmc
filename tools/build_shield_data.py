"""Compile verified default shield/weapon data from pinned 26.1 references."""
import argparse, hashlib, json, math
from pathlib import Path
from zipfile import ZipFile

def build(reference,jar):
    out=Path(__file__).resolve().parents[1]/'mcserver/data'
    raw=(reference/'vitals-reference/item_components.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest()==json.loads((out/'vitals.json').read_bytes())['sources']['vitals-reference/item_components.json']
    assert hashlib.sha256(jar.read_bytes()).hexdigest()=='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    components=json.loads(raw)
    shield=components['shield']['minecraft:blocks_attacks']
    assert shield['item_damage']==dict(base=1.,factor=1.,threshold=3.)
    assert shield['block_delay_seconds']==.25
    items=json.loads((reference/'items.json').read_bytes())
    delays={row['id']:components[row['name']].get('minecraft:weapon',{}).get('disable_blocking_for_seconds',0.)
            for row in items}
    with ZipFile(jar) as z:
        def tag(name):
            result=set()
            for v in json.loads(z.read('data/minecraft/tags/damage_type/'+name+'.json'))['values']:
                if v.startswith('#'):result.update(tag(v.split(':')[-1]))
                else:result.add(v)
            return sorted(result)
        bypass=tag('bypasses_shield')
        projectiles=tag('is_projectile')
    assert all(isinstance(s,str) and not s.startswith('#') for s in bypass+projectiles)
    data=dict(version='26.1',protocol=775,components_sha256=hashlib.sha256(raw).hexdigest(),
              delay_ticks=5,duration_ticks=72000,angle_degrees=90.,disable_scale=1.,
              item_damage=shield['item_damage'],bypass=bypass,projectiles=projectiles,
              block_sound=shield['block_sound'],disabled_sound=shield['disabled_sound'],
              disable_items={k:v for k,v in delays.items() if v})
    (out/'shield.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('reference',type=Path);p.add_argument('jar',type=Path)
    args=p.parse_args();build(args.reference,args.jar)
