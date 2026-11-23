"""Build compact default consumables from explicitly supplied exact-version data."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct

RECORD=struct.Struct('>HBBfHHHHH')


def float32(value):return struct.unpack('>f',struct.pack('>f',value))[0]
def ticks(seconds):return int(float32(float32(seconds)*20))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path)
    parser.add_argument('--output',type=Path,default=Path('mcserver/data'));args=parser.parse_args()
    root=args.reference;raw=(root/'vitals-reference/item_components.json').read_bytes();components=json.loads(raw)
    native_raw=(root/'food-reference/native-food-evidence.json').read_bytes();native=json.loads(native_raw)
    assert native['minecraft']=='26.1' and native['protocol']==775
    item_raw=(root/'items.json').read_bytes();item_ids={row['name']:row['id'] for row in json.loads(item_raw)}
    effect_raw=(root/'crafting-reference/effects.json').read_bytes()
    effect_ids={re.sub(r'(?<!^)(?=[A-Z])','_',row['name']).lower():row['id'] for row in json.loads(effect_raw)}
    programs=bytearray();rows=[];names=[]
    for name,component in sorted(components.items(),key=lambda pair:item_ids[pair[0]]):
        if 'minecraft:consumable' not in component:continue
        consumable=component['minecraft:consumable'];food=component.get('minecraft:food',{})
        flags=(1 if food else 0)|(2 if food.get('can_always_eat',False) else 0)|(4 if consumable.get('animation','eat')=='drink' else 0)
        if name=='ominous_bottle':flags|=8
        start=len(programs)
        for effect in consumable.get('on_consume_effects',[]):
            kind=effect['type'].removeprefix('minecraft:')
            if kind=='apply_effects':
                effects=effect['effects'];programs.extend(struct.pack('>BfB',1,effect.get('probability',1.),len(effects)))
                for value in effects:
                    effect_id=effect_ids[value['id'].removeprefix('minecraft:')]
                    bits=(1 if value.get('ambient',False) else 0)|(2 if value.get('show_particles',True) else 0)|(4 if value.get('show_icon',True) else 0)
                    programs.extend(struct.pack('>BBIB',effect_id,value.get('amplifier',0),value.get('duration',0),bits))
            elif kind=='remove_effects':
                values=effect['effects'];values=[values] if isinstance(values,str) else values
                programs.extend((2,len(values)));programs.extend(effect_ids[value.removeprefix('minecraft:')] for value in values)
            elif kind=='clear_all_effects':programs.append(3)
            elif kind=='teleport_randomly':programs.extend(struct.pack('>Bf',4,effect.get('diameter',16.)))
            elif kind=='play_sound':
                value=effect['sound'].encode('utf-8');programs.extend(struct.pack('>BH',5,len(value)));programs.extend(value)
            else:raise ValueError('unsupported consume effect '+kind)
        nutrition=food.get('nutrition',0);saturation=food.get('saturation',0.)
        remainder=component.get('minecraft:use_remainder',{}).get('id','').removeprefix('minecraft:')
        remainder_id=item_ids[remainder] if remainder else 65535
        rows.append(RECORD.pack(item_ids[name],nutrition,flags,saturation,ticks(consumable.get('consume_seconds',1.6)),remainder_id,
            ticks(component.get('minecraft:use_cooldown',{}).get('seconds',0.)),start,len(programs)-start));names.append(name)
    metadata={'format':1,'version':'26.1','protocol':775,'record_size':RECORD.size,'count':len(rows),
        'food_count':sum(bool(components[name].get('minecraft:food')) for name in names),'names':names,'effect_ids':effect_ids,
        'sources':{'item_components':hashlib.sha256(raw).hexdigest(),'items':hashlib.sha256(item_raw).hexdigest(),'effects':hashlib.sha256(effect_raw).hexdigest(),
            'native_food_evidence':hashlib.sha256(native_raw).hexdigest(),'native_client':native['artifact_sha256']},
        'native_specials':{'ominous_bottle':{'duration':native['constants']['EFFECT_DURATION'],
            'effect_id':effect_ids[native['verified_rules']['ominous_effect']],
            'flags':native['verified_rules']['ominous_effect_flags']},
            'chorus_fruit':{'sound':native['verified_rules']['chorus_sound'],'status':native['verified_rules']['chorus_entity_status']}},
        'urls':['https://github.com/misode/mcmeta/tree/26.1-summary/item_components','https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1'],
        'defaults_source':'https://github.com/Minestom/Minestom/blob/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server/item/component/Consumable.java'}
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'consumables.bin').write_bytes(b''.join(rows));(args.output/'consume_effects.bin').write_bytes(programs)
    (args.output/'consumables.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'{len(rows)} consumables ({metadata["food_count"]} foods), {len(rows)*RECORD.size} record bytes, {len(programs)} effect-program bytes')


if __name__=='__main__':main()
