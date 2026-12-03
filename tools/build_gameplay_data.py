"""Build compact 26.1 gameplay tables from local minecraft-data reference files.
Run: python tools/build_gameplay_data.py /path/to/data/pc/26.1
Runtime needs no download or third-party library.
"""
import hashlib
import json
import struct
import sys
from pathlib import Path


def build(source, output):
    blocks = json.loads((source/'blocks.json').read_text(encoding='utf-8'))
    items = json.loads((source/'items.json').read_text(encoding='utf-8'))
    by_name = {b['name']: b for b in blocks}
    flags = bytearray(max(b['maxStateId'] for b in blocks)+1)
    wet_plants = {'seagrass','tall_seagrass','kelp','kelp_plant','bubble_column'}
    for b in blocks:
        for state in range(b['minStateId'],b['maxStateId']+1):
            offset = state-b['minStateId']
            properties = {}
            for prop in reversed(b['states']):
                value=offset%prop['num_values']; offset//=prop['num_values']
                properties[prop['name']] = (value==0) if prop['type']=='bool' else prop['values'][value]
            wet = b['name'] in {'water','lava'} | wet_plants or properties.get('waterlogged',False)
            # Only simple plants/air/water are replaceable. No material simulation.
            replace = b['name'] in {'air','cave_air','void_air','water','short_grass','fern','dead_bush','dandelion','poppy','snow'}
            solid = b['boundingBox']=='block'
            flags[state] = wet | (replace << 1) | (solid << 2)
    mapping = [65535]*(max(i['id'] for i in items)+1)
    stacks = bytearray(len(mapping))
    for item in items:
        stacks[item['id']]=min(99,item['stackSize'])
        block=by_name.get('redstone_wire' if item['name']=='redstone' else item['name'])
        if block:
            mapping[item['id']]=block['defaultState']
    crop_file=Path(__file__).resolve().parents[1]/'mcserver/data/crops.json'
    native_seeds=json.loads(crop_file.read_bytes())['seeds']
    item_ids={item['name']:item['id'] for item in items}
    for name,(identity,block,state,count) in native_seeds.items():
        entry=by_name[block]
        if (item_ids[name],entry['defaultState'],entry['maxStateId']-entry['minStateId']+1)!=(identity,state,count):
            raise ValueError('26.1 crop mapping differs from the native item: '+name)
        mapping[identity]=state
    output.mkdir(exist_ok=True,parents=True)
    reverse = [65535]*len(flags)
    for item in items:
        name = item['name']
        variants = ['redstone_wire' if name == 'redstone' else name]
        if name.endswith('_sign'):
            suffix = '_hanging_sign' if name.endswith('_hanging_sign') else '_sign'
            variants.append(name.removesuffix(suffix) + '_wall' + suffix)
        for variant in variants:
            block = by_name.get(variant)
            if block and item['id']:
                for state in range(block['minStateId'], block['maxStateId'] + 1):
                    reverse[state] = item['id']
    (output/'state_items.bin').write_bytes(struct.pack('<'+'H'*len(reverse),*reverse))
    names=('air','stone','dirt','grass_block','sand','gravel','water','bedrock','oak_log','oak_leaves','short_grass','poppy','dandelion')
    defaults={name:by_name[name]['defaultState'] for name in names}
    # Persistent leaves keep the visual terrain independent of a decay module.
    leaves=by_name['oak_leaves']; props={'distance':'7','persistent':True,'waterlogged':False}; offset=0
    for prop in leaves['states']:
        value=(0 if props[prop['name']] else 1) if prop['type']=='bool' else prop['values'].index(props[prop['name']])
        offset=offset*prop['num_values']+value
    defaults['oak_leaves']=leaves['minStateId']+offset
    output.mkdir(exist_ok=True,parents=True)
    (output/'block_flags.bin').write_bytes(flags)
    (output/'item_states.bin').write_bytes(struct.pack('<'+'H'*len(mapping),*mapping))
    (output/'item_stacks.bin').write_bytes(stacks)
    metadata={'version':'26.1','protocol':775,'materials':defaults,'items':{i['name']:i['id'] for i in items if i['name'] in names},'sources':{name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in ('blocks.json','items.json','protocol.json')},'source_url':'https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1'}
    (output/'gameplay.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    build(Path(sys.argv[1]),Path(__file__).resolve().parents[1]/'mcserver/data')
