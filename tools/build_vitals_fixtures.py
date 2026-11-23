"""Independent source-schema fixture encoder; does not import project code."""
from pathlib import Path
import argparse,hashlib,json,struct

parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);args=parser.parse_args()
base=Path(__file__).resolve().parents[1]
raw=(args.source/'protocol.json').read_bytes();source=json.loads(raw)


def encode(kind,value,scope):
    if isinstance(kind,str):
        formats={'i8':'>b','u8':'>B','i32':'>i','i64':'>q','f32':'>f','f64':'>d'}
        if kind in formats:return struct.pack(formats[kind],value)
        if kind=='bool':return bytes((bool(value),))
        if kind=='varint':
            number=value&0xffffffff;out=[]
            while number>127:out.append((number&127)|128);number>>=7
            return bytes(out+[number])
        if kind=='string':
            data=value.encode('utf-8');return encode('varint',len(data),scope)+data
        if kind=='position':
            x,y,z=value
            return struct.pack('>Q',((x&0x3ffffff)<<38)|((z&0x3ffffff)<<12)|(y&0xfff))
        if kind=='anonymousNbt':
            data=value.encode('utf-8');return b'\x08'+struct.pack('>H',len(data))+data
        return encode(scope[kind] if kind in scope else source['types'][kind],value,scope)
    name,options=kind
    if name=='container':return b''.join(encode(field['type'],value[field['name']],scope) for field in options)
    if name=='mapper':return encode(options['type'],value,scope)
    if name=='option':return bytes((value is not None,))+(encode(options,value,scope) if value is not None else b'')
    if name=='array':return encode(options['countType'],len(value),scope)+b''.join(encode(options['type'],v,scope) for v in value)
    raise ValueError(kind)


cases=[]
def case(cls,name,args,values,direction='toClient'):
    types=source['play'][direction]['types'];mapping=types['packet'][1][0]['type'][1]['mappings']
    packet_id=int(next(key for key,value in mapping.items() if value==name),16)
    cases.append({'class':cls,'name':name,'direction':direction,'id':packet_id,'args':args,
                  'hex':encode(types['packet_'+name],values,types).hex()})


case('Attack','attack',{'entity_id':300},{'entityId':300},'toServer')
case('ClientCommand','client_command',{'action':0},{'actionId':0},'toServer')
case('UpdateHealth','update_health',{'health':17.5,'food':14,'saturation':3.25},{'health':17.5,'food':14,'foodSaturation':3.25})
case('SetExperience','experience',{'progress':.5,'level':130,'total':400},{'experienceBar':.5,'level':130,'totalExperience':400})
case('ServerDifficulty','difficulty',{'difficulty':2,'locked':True},{'difficulty':2,'difficultyLocked':True})
case('SetSpawnPosition','spawn_position',{'dimension':'minecraft:overworld','position':[-1,70,2],'yaw':45.,'pitch':-12.},
     {'globalPos':{'dimensionName':'minecraft:overworld','location':[-1,70,2]},'yaw':45.,'pitch':-12.})
for death in (None,['minecraft:overworld',[-1,70,2]]):
    case('Respawn','respawn',{'dimension_type':1,'dimension':'minecraft:the_nether','game_mode':0,'previous_game_mode':255,
        'is_flat':False,'death_location':death,'copy_data':3,'hashed_seed':123,'portal_cooldown':20,'sea_level':32},
        {'worldState':{'dimension':1,'name':'minecraft:the_nether','hashedSeed':123,'gamemode':0,'previousGamemode':255,
            'isDebug':False,'isFlat':False,'death':None if death is None else {'dimensionName':death[0],'location':death[1]},
            'portalCooldown':20,'seaLevel':32},'copyMetadata':3})
case('DeathCombatEvent','death_combat_event',{'entity_id':300,'message':{'type':'string','value':'fell'}},{'playerId':300,'message':'fell'})
for position in (None,[-1.,64.5,2.]):
    case('DamageEvent','damage_event',{'entity_id':300,'damage_type_id':34,'cause':8,'direct':8,'position':position},
         {'entityId':300,'sourceTypeId':34,'sourceCauseId':8,'sourceDirectId':8,
          'sourcePosition':None if position is None else dict(zip(('x','y','z'),position))})
case('HurtAnimation','hurt_animation',{'entity_id':300,'yaw':-90.},{'entityId':300,'yaw':-90.})
case('EntityStatus','entity_status',{'entity_id':300,'status':3},{'entityId':300,'entityStatus':3})
case('EntityAttributes','entity_update_attributes',{'entity_id':300,'attributes':[[19,40.,[['example:bonus',4.,0]]]]},
     {'entityId':300,'properties':[{'key':19,'value':40.,'modifiers':[{'uuid':'example:bonus','amount':4.,'operation':0}]}]})
result={'source_url':'https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/protocol.json',
        'source_sha256':hashlib.sha256(raw).hexdigest(),'method':'independent interpreter of the target JSON schema; no project codec import','cases':cases}
items=json.loads((args.source/'items.json').read_text(encoding='utf-8'))
result['combat_item_ids']={i['name']:i['id'] for i in items if i['name'] in
    ('iron_sword','diamond_boots','diamond_leggings','diamond_chestplate','diamond_helmet','wooden_spear')}
(base/'tests/data/vitals_wire.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
print('Generated',len(cases),'source-schema wire fixtures')
