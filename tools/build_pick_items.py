"""Compile supported 26.1 living entity pick results from pinned registries."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys


def build(reference, block_probe):
    data = Path(__file__).resolve().parents[1]/'mcserver/data'
    sources = json.loads((data/'vitals.json').read_bytes())['sources']
    def load(name):
        raw = (reference/name).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=sources[name]:
            raise ValueError('26.1 reference mismatch: '+name)
        return json.loads(raw)
    items = {entry['name']:entry['id'] for entry in load('items.json')}
    components = load('vitals-reference/item_components.json')
    protocol = load('protocol.json')['play']['toServer']['types']
    assert protocol['packet'][1][0]['type'][1]['mappings']['0x25']=='pick_item_from_entity'
    assert protocol['packet_pick_item_from_entity']==['container',[
        {'name':'entityId','type':'varint'}, {'name':'includeData','type':'bool'}]]
    # Mob.getPickResult uses SpawnEggItem.byId. ArmorStand overrides it.
    results = {'minecraft:armor_stand':items['armor_stand']}
    for name, defaults in components.items():
        if name.endswith('_spawn_egg'):
            kind = defaults['minecraft:entity_data']['id']
            assert kind not in results
            results[kind] = items[name]
    living = json.loads((data/'living_entities.json').read_bytes())['types']
    probe = block_probe.read_text(encoding='utf-8')
    native = dict(re.findall(r'\[STDOUT\]: entity_pick (\S+) (\d+)',probe))
    table = bytearray(2*(1+max(row[1] for row in living)))
    for name, identity, _, _ in living:
        key='minecraft:'+name
        assert int(native[key])==results.get(key,0),key
        struct.pack_into('>H',table,2*identity,int(native[key]))
    (data/'living_pick_items.bin').write_bytes(table)
    print(len(table),'bytes for',sum(bool(value) for value, in struct.iter_unpack('>H',table)),'pick results')
    rows = re.findall(r'^.*?\[STDOUT\]: pick (\d+) (\S+) (\S+)$',probe,re.M)
    baseline = list(struct.iter_unpack('<H',(data/'state_items.bin').read_bytes()))
    assert len(rows)==len(baseline)==29873
    sys.path.insert(0,str(data.parents[1]))
    from mcserver.protocol.packets.gameplay import ItemStack
    props = bytearray(b'\0')
    offsets = {}
    def result(value):
        number,*pairs = value.split(',')
        offset = 0
        if pairs:
            payload = ItemStack(int(number)).with_block_state(dict(pair.split('=') for pair in pairs)).components[0][1]
            if payload not in offsets:
                offsets[payload] = len(props)
                props.append(len(payload))
                props.extend(payload)
            offset = offsets[payload]
        return int(number),offset
    runs = []
    for expected,(identity,normal,with_data) in enumerate(rows):
        assert int(identity)==expected
        original = baseline[expected][0]
        if normal==with_data==str(0 if original==65535 else original):continue
        values = (*result(normal),*result(with_data))
        if runs and runs[-1][1]+1==expected and runs[-1][2]==values:
            runs[-1][1]=expected
        else:runs.append([expected,expected,values])
    out = bytearray(struct.pack('>H',len(runs)))
    for low,high,values in runs:out.extend(struct.pack('>6H',low,high,*values))
    out.extend(props)
    (data/'block_pick_overrides.bin').write_bytes(out)
    print(len(runs),'block ranges in',len(out),'bytes')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('reference',type=Path)
    parser.add_argument('block_probe',type=Path)
    args=parser.parse_args()
    build(args.reference,args.block_probe)
