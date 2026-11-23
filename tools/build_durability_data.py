"""Compile melee wear costs and the verified 26.1 non-armor Unbreaking rule."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile


def build(reference,jar):
    project = Path(__file__).resolve().parents[1]
    data = project/'mcserver/data'
    components_path = reference/'vitals-reference/item_components.json'
    components_raw = components_path.read_bytes()
    metadata = json.loads((data/'vitals.json').read_text(encoding='utf-8'))
    assert hashlib.sha256(components_raw).hexdigest() == metadata['sources']['vitals-reference/item_components.json']
    items_raw = (reference/'items.json').read_bytes()
    assert hashlib.sha256(items_raw).hexdigest() == metadata['sources']['items.json']
    assert hashlib.sha256(jar.read_bytes()).hexdigest() == 'bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    components = json.loads(components_raw)
    rows = json.loads(items_raw)
    costs = bytearray(max(row['id'] for row in rows)+1)
    for row in rows:
        weapon = components[row['name']].get('minecraft:weapon')
        cost = weapon.get('item_damage_per_attack',1) if weapon is not None else 0
        if not 0 <= cost <= 128:raise ValueError('unsupported melee damage cost')
        costs[row['id']] = cost
    with ZipFile(jar) as archive:
        resource = archive.read('data/minecraft/enchantment/unbreaking.json')
        rule = json.loads(resource)['effects']['minecraft:item_damage'][1]
    assert rule['requirements']['condition']=='minecraft:inverted'
    assert rule['requirements']['term']['predicate']['items']=='#minecraft:enchantable/armor'
    chance = rule['effect']['chance']
    assert rule['effect']['type']=='minecraft:remove_binomial'
    assert chance == {'type':'minecraft:fraction',
                      'denominator':{'type':'minecraft:linear','base':2.,'per_level_above_first':1.},
                      'numerator':{'type':'minecraft:linear','base':1.,'per_level_above_first':1.}}
    (data/'weapon_damage.bin').write_bytes(costs)
    record = dict(minecraft='26.1',protocol=775,weapon_default_cost=1,
                  unbreaking_numerator=1.,unbreaking_denominator_offset=1.,
                  max_cost=128,mainhand_break_status=47,
                  components_sha256=hashlib.sha256(components_raw).hexdigest(),
                  unbreaking_sha256=hashlib.sha256(resource).hexdigest())
    (data/'durability.json').write_text(json.dumps(record,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(costs),'melee wear records')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('reference',type=Path)
    parser.add_argument('jar',type=Path)
    args=parser.parse_args()
    build(args.reference,args.jar)
