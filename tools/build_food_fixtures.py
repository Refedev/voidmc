"""Independent target-schema bytes; deliberately never import mcserver."""
import argparse
import hashlib,json,struct
from pathlib import Path


def vint(value):
    value&=0xffffffff;result=bytearray()
    while value>=128:result.append((value&127)|128);value>>=7
    result.append(value);return bytes(result)
def string(value):
    data=value.encode('utf-8');return vint(len(data))+data


def main():
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path)
    parser.add_argument('--output',type=Path,default=Path('tests/data/food_wire.json'));args=parser.parse_args()
    raw=(args.reference/'protocol.json').read_bytes();data=json.loads(raw);types=data['play']['toClient']['types']
    mapping={value:int(key,16) for key,value in types['packet'][1][0]['type'][1]['mappings'].items()}
    component_mapping=data['types']['SlotComponentType'][1]['mappings']
    assert component_mapping['53']=='suspicious_stew_effects' and component_mapping['63']=='ominous_bottle_amplifier'
    assert types['packet_set_player_inventory']==['container',[{'name':'slotId','type':'varint'},{'name':'contents','type':'Slot'}]]
    assert [field['type'] for field in types['packet_entity_effect'][1]]==['varint','varint','varint','varint','u8']
    assert data['types']['ItemSoundEvent']==['container',[{'name':'soundName','type':'string'},{'name':'fixedRange','type':['option','f32']}]]
    assert data['types']['soundSource'][1]['mappings']['7']=='player'
    cases=[]
    def add(cls,name,arguments,body):cases.append({'class':cls,'id':mapping[name],'args':arguments,'hex':body.hex()})
    add('EntityEffect','entity_effect',dict(entity_id=300,effect_id=17,amplifier=2,duration=600,flags=6),vint(300)+vint(17)+vint(2)+vint(600)+b'\x06')
    add('EntityEffect','entity_effect',dict(entity_id=1,effect_id=0,amplifier=0,duration=-1,flags=1),b'\x01\x00\x00'+vint(-1)+b'\x01')
    add('RemoveEntityEffect','remove_entity_effect',dict(entity_id=300,effect_id=17),vint(300)+vint(17))
    add('SetCooldown','set_cooldown',dict(group='minecraft:chorus_fruit',ticks=20),string('minecraft:chorus_fruit')+vint(20))
    sound='minecraft:entity.generic.eat'
    add('NamedSound','sound_effect',dict(sound=sound,category=7,position=[-1.25,64.,2.5],volume=1.,pitch=.9,seed=123),
        b'\x00'+string(sound)+b'\x00\x07'+struct.pack('>iii',-10,512,20)+struct.pack('>ffq',1.,.9,123))
    result={'version':'26.1','protocol':775,'protocol_sha256':hashlib.sha256(raw).hexdigest(),'cases':cases}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(f'{len(cases)} independent use/effect wire fixtures')


if __name__=='__main__':main()
