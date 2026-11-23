"""Independent wire fixtures from 26.1 schema. Does not import mcserver."""
import argparse
import hashlib
import json
from pathlib import Path
import struct


def varint(value):
    out=bytearray();value&=0xffffffff
    while True:
        byte=value&127;value>>=7;out.append(byte|(128 if value else 0))
        if not value:return bytes(out)


def string(value):
    data=value.encode('utf-8');return varint(len(data))+data


def main(source):
    raw=(source/'protocol.json').read_bytes();protocol=json.loads(raw)
    types=protocol['play']['toClient']['types']
    assert types['packet_block_break_animation']==['container',[
        {'name':'entityId','type':'varint'},{'name':'location','type':'position'},{'name':'destroyStage','type':'i8'}]]
    mapping=types['packet'][1][0]['type'][1]['mappings']
    packet_id=next(int(k,16) for k,v in mapping.items() if v=='block_break_animation')
    cases=[]
    for entity,pos,stage in ((300,(-17,-64,32),-1),(1,(33554431,319,-33554432),9)):
        x,y,z=pos;packed=((x&0x3ffffff)<<38)|((z&0x3ffffff)<<12)|(y&0xfff)
        cases.append({'entity_id':entity,'position':pos,'stage':stage,'hex':(varint(entity)+struct.pack('>Qb',packed,stage)).hex()})
    selected=set(('stone','dirt','cobblestone','oak_log','oak_leaves','oak_sapling','apple','diamond','diamond_ore',
        'wooden_pickaxe','wooden_axe','iron_pickaxe','diamond_pickaxe','shears','diamond_helmet','bucket','water_bucket',
        'oak_door','red_bed','oak_slab','snowball','snow','wheat','wheat_seeds','beehive','sunflower','poppy','sand',
        'decorated_pot','golden_pickaxe','iron_sword','string','large_fern','stick','copper_golem_statue'))
    item_raw=(source/'items.json').read_bytes();items=json.loads(item_raw)
    names={i['name']:i['id'] for i in items if i['name'] in selected}
    assert set(names)==selected
    component_ids={name:int(value) for value,name in protocol['types']['SlotComponentType'][1]['mappings'].items()}
    component_data=protocol['types']['SlotComponent'][1][1]['type'][1]['fields']
    assert component_ids['damage']==3 and component_ids['block_state']==76 and component_data['damage']=='varint'
    assert component_data['block_state']==['container',[{'name':'properties','type':['array',{
        'countType':'varint','type':['container',[{'name':'name','type':'string'},{'name':'value','type':'string'}]]}]}]]
    slots=[]
    for name,count,kind,values,payload in (
        ('diamond_pickaxe',1,'damage',300,varint(300)),
        ('copper_golem_statue',2,'block_state',{'copper_golem_pose':'sitting'},varint(1)+string('copper_golem_pose')+string('sitting')),
    ):
        prefix=varint(count)+varint(names[name])+b'\x01\x00'+varint(component_ids[kind])
        slots.append({'name':name,'count':count,'component':kind,'value':values,
            'slot_hex':(prefix+payload).hex(),'untrusted_hex':(prefix+varint(len(payload))+payload).hex()})
    target=Path(__file__).resolve().parents[1]/'tests/data/survival_wire.json'
    result={'source_url':'https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/protocol.json',
        'source_sha256':hashlib.sha256(raw).hexdigest(),'items_sha256':hashlib.sha256(item_raw).hexdigest(),
        'method':'independent target-schema field assertions and standard struct/VarInt encoding; no project imports',
        'break_animation_id':packet_id,'break_animation':cases,'items':names,'slots':slots}
    target.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);main(parser.parse_args().source)
