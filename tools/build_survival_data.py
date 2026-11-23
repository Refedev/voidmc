"""Compile opt-in 26.1 item/mining/loot data from local primary references."""
import argparse
import hashlib
import json
from pathlib import Path
import struct


def item_and_mining(source,output,tags_path):
    blocks=json.loads((source/'blocks.json').read_text(encoding='utf-8'))
    items=json.loads((source/'items.json').read_text(encoding='utf-8'))
    components=json.loads((source/'vitals-reference/item_components.json').read_text(encoding='utf-8'))
    tags=json.loads(tags_path.read_text(encoding='utf-8'))
    by_name={'minecraft:'+b['name']:b['id'] for b in blocks};mask_size=(len(blocks)+7)//8
    def block_ids(value):
        if isinstance(value,list):return {i for entry in value for i in block_ids(entry)}
        if value.startswith('#'):return set(tags['minecraft:block'][value[1:]])
        return {by_name[value]}
    groups=[];group_ids={};records=bytearray((max(i['id'] for i in items)+1)*7)
    armor={'head':1,'chest':2,'legs':3,'feet':4}
    for item in items:
        data=components[item['name']];tool=data.get('minecraft:tool');index=65535;damage=0;flags=0
        if tool is not None:
            program=bytearray(struct.pack('<fB',tool.get('default_mining_speed',1.),len(tool['rules'])))
            for rule in tool['rules']:
                mask=bytearray(mask_size)
                for block_id in block_ids(rule['blocks']):mask[block_id>>3]|=1<<(block_id&7)
                correct=0 if 'correct_for_drops' not in rule else 2 if rule['correct_for_drops'] else 1
                program.extend(struct.pack('<fB',rule.get('speed',-1.),correct));program.extend(mask)
            frozen=bytes(program)
            if frozen not in group_ids:group_ids[frozen]=len(groups);groups.append(frozen)
            index=group_ids[frozen]
            damage=tool.get('damage_per_block',1) if data.get('minecraft:max_damage',0) else 0
            flags=not tool.get('can_destroy_blocks_in_creative',True)
        struct.pack_into('<HBBHB',records,item['id']*7,data.get('minecraft:max_damage',0),
            armor.get(data.get('minecraft:equippable',{}).get('slot'),0),damage,index,flags)
    hardness=bytearray();mineable=bytearray();required=bytearray()
    for block in blocks:
        hardness.extend(struct.pack('<f',block['hardness']))
        mineable.append(block['diggable'] and block['hardness']>=0 and block['name'] not in ('water','lava','bubble_column'))
        required.append(bool(block.get('harvestTools')))
    offsets=[0]
    for group in groups:offsets.append(offsets[-1]+len(group))
    output.mkdir(parents=True,exist_ok=True)
    (output/'item_metadata.bin').write_bytes(records)
    (output/'mining_blocks.bin').write_bytes(hardness+mineable+required)
    (output/'mining_tools.bin').write_bytes(struct.pack('<'+'I'*len(offsets),*offsets)+b''.join(groups))
    names=bytearray();ordered=[];by_id=[0]*len(items)
    for item in sorted(items,key=lambda item:item['name']):
        at=len(names);ordered.append(at);by_id[item['id']]=at
        names.extend(struct.pack('<H',item['id']));names.extend(item['name'].encode('utf-8')+b'\0')
    (output/'item_names.bin').write_bytes(struct.pack('<H',len(items))+
        struct.pack('<'+'I'*len(items),*ordered)+struct.pack('<'+'I'*len(items),*by_id)+names)
    metadata={'version':'26.1','protocol':775,'block_count':len(blocks),'item_count':len(records)//7,
        'tool_groups':len(groups),'rule_mask_bytes':mask_size,'sources':{
            name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in
            ('blocks.json','items.json','protocol.json','vitals-reference/item_components.json')},
        'tags_sha256':hashlib.sha256(tags_path.read_bytes()).hexdigest(),
        'source_urls':['https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1',
            'https://github.com/misode/mcmeta/tree/26.1-summary/item_components']}
    (output/'survival.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(records)//7,'item records and',len(groups),'shared mining tool groups')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);parser.add_argument('--tags',type=Path)
    args=parser.parse_args();output=Path(__file__).resolve().parents[1]/'mcserver/data'
    item_and_mining(args.source,output,args.tags or output/'tags.json')
