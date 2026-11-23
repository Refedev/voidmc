"""Compile opt-in 26.1 health/combat metadata from local primary references.

source contains protocol.json/entities.json/items.json, minestom/EntityPose.java,
and vitals-reference/{EntityStatuses.java,item_components.json,...}.
The default item component source is misode/mcmeta tag 26.1-summary.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct


def build(source,output):
    protocol=json.loads((source/'protocol.json').read_text(encoding='utf-8'))
    player=next(e for e in json.loads((source/'entities.json').read_text(encoding='utf-8')) if e['name']=='player')
    attributes=protocol['play']['toClient']['types']['packet_entity_update_attributes'][1][1]['type'][1]['type'][1][0]['type'][1]['mappings']
    statuses=(source/'vitals-reference/EntityStatuses.java').read_text(encoding='utf-8')
    poses=(source/'minestom/EntityPose.java').read_text(encoding='utf-8').split('{',1)[1].split('}',1)[0]
    pose_names=re.findall(r'\b[A-Z][A-Z_]+\b',poses)
    metadata={'version':'26.1','protocol':775,'player_width':player['width'],'player_height':player['height'],
        'health_key':player['metadataKeys'].index('health'),'absorption_key':player['metadataKeys'].index('player_absorption'),
        'dying_pose':pose_names.index('DYING'),
        'death_status':int(re.search(r'PLAY_DEATH_SOUND\s*=\s*(\d+)',statuses)[1]),
        'attributes':{value:int(key) for key,value in attributes.items()
                      if value in ('generic.max_health','generic.attack_damage','generic.attack_speed','generic.armor','generic.armor_toughness')},
        'sources':{},'source_urls':[
            'https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1',
            'https://github.com/misode/mcmeta/tree/26.1-summary/item_components',
            'https://github.com/Minestom/Minestom/tree/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server']}
    for name in ('protocol.json','entities.json','items.json','minestom/EntityPose.java',
                 'vitals-reference/EntityStatuses.java','vitals-reference/item_components.json',
                 'vitals-reference/RespawnPacket.java','vitals-reference/DamageEventPacket.java','vitals-reference/Player.java'):
        metadata['sources'][name]=hashlib.sha256((source/name).read_bytes()).hexdigest()
    items=json.loads((source/'items.json').read_text(encoding='utf-8'))
    components=json.loads((source/'vitals-reference/item_components.json').read_text(encoding='utf-8'))
    output.mkdir(parents=True,exist_ok=True)
    count=max(i['id'] for i in items)+1;records=bytearray(count*22)
    slot_bits={'feet':4,'legs':8,'chest':16,'head':32,'armor':60}
    for item in items:
        data=components[item['name']];values=[0.,0.,0.,0.,float(data.get('minecraft:minimum_attack_charge',0.))];mask=0
        for mod in data.get('minecraft:attribute_modifiers',()):
            kind=mod['type'];slot=mod.get('slot','any')
            field={'minecraft:attack_damage':0,'minecraft:attack_speed':1,'minecraft:armor':2,'minecraft:armor_toughness':3}.get(kind)
            if field is None:continue
            if mod['operation']!='add_value':raise ValueError('unsupported default attribute operation: '+item['name'])
            if field<2 and slot in ('mainhand','hand','any'):values[field]+=mod['amount']
            elif field>=2 and slot in slot_bits:values[field]+=mod['amount'];mask|=slot_bits[slot]
        unsupported=any(k in data for k in ('minecraft:piercing_weapon','minecraft:kinetic_weapon','minecraft:attack_range'))
        struct.pack_into('>5fBB',records,item['id']*22,*values,mask,unsupported)
    (output/'combat_stats.bin').write_bytes(records)
    metadata['combat_record_size']=22;metadata['item_count']=count
    (output/'vitals.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    print('Generated health metadata and',count,'compact combat records')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);args=parser.parse_args()
    build(args.source,Path(__file__).resolve().parents[1]/'mcserver/data')
