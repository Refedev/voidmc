"""Pinned 26.1 ordinary-arrow/bow defaults; no runtime Java dependency."""
import argparse,hashlib,json,struct
from pathlib import Path
from zipfile import ZipFile

def f32(v):return struct.unpack('>f',struct.pack('>f',v))[0]

def build(reference,jar):
    out=Path(__file__).resolve().parents[1]/'mcserver/data'
    hashes=json.loads((out/'vitals.json').read_text(encoding='utf-8'))['sources']
    inputs={name:(reference/name).read_bytes() for name in ('protocol.json','entities.json','items.json','vitals-reference/item_components.json')}
    for name,raw in inputs.items():assert hashlib.sha256(raw).hexdigest()==hashes[name],name
    digest=hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest=='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    protocol=json.loads(inputs['protocol.json'])
    assert protocol['play']['toServer']['types']['packet_tick_end']==['container',[]]
    names=protocol['play']['toServer']['types']['packet'][1][0]['type'][1]['mappings']
    assert names['0x0d']=='tick_end'
    entity=next(row for row in json.loads(inputs['entities.json']) if row['name']=='arrow')
    items={row['name']:row['id'] for row in json.loads(inputs['items.json'])}
    meta=json.loads((out/'item_entities.json').read_text(encoding='utf-8'))
    components=json.loads(inputs['vitals-reference/item_components.json'])
    assert components['bow']['minecraft:max_damage']==384
    resources={}
    with ZipFile(jar) as z:
        for name in ('power','punch','infinity','flame'):
            raw=z.read('data/minecraft/enchantment/'+name+'.json')
            resources[name]=hashlib.sha256(raw).hexdigest()
        flame=json.loads(z.read('data/minecraft/enchantment/flame.json'))
        ignition,=flame['effects']['minecraft:projectile_spawned']
        assert ignition['effect']['type']=='minecraft:ignite' and flame['max_level']==1
        ammo=json.loads(z.read('data/minecraft/tags/item/arrows.json'))['values']
        assert all(not value.startswith('#') for value in ammo)
        sounds=z.read('net/minecraft/sounds/SoundEvents.class')
        assert all(name in sounds for name in (b'entity.arrow.shoot',b'entity.arrow.hit'))
    data=dict(version='26.1',protocol=775,jar_sha256=digest,
              sources={name:hashlib.sha256(raw).hexdigest() for name,raw in inputs.items()},
              enchantment_sources=resources,entity_type=entity['id'],width=entity['width'],height=entity['height'],
              bow_item=items['bow'],arrow_item=items['arrow'],ammo_items=[items[v.split(':')[-1]] for v in ammo],
              metadata_keys={name:entity['metadataKeys'].index(name) for name in ('shared_flags','flags','in_ground')},
              metadata_types={'flags':0,'boolean':meta['metadata_types']['boolean']},
              flame_ticks=int(ignition['effect']['duration']*20),flame_level=flame['max_level'],
              # AbstractArrow.onHitEntity in the pinned jar calls Entity.igniteForSeconds(5.0F).
              target_fire_seconds=5.,
              duration_ticks=72000,charge_ticks=20,update_ticks=20,ground_lifetime_ticks=1200,shake_ticks=7,
              gravity=.05,air_inertia=f32(.99),water_inertia=f32(.6),base_damage=2.,speed=3.,spread=.0172275,
              impact_offset=.05000000074505806,eye_offset=.10000000149011612,
              eye_heights={k:f32(v) for k,v in (('standing',1.62),('crouching',1.27),('swimming',.4))})
    (out/'bow.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    print('Compiled ordinary arrow type',entity['id'],'and',len(ammo),'native ammo item IDs')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path);parser.add_argument('jar',type=Path)
    args=parser.parse_args();build(args.reference,args.jar)
