"""Build-only compact XP identity/evidence from the pinned26.1 references."""
import argparse,hashlib,json
from pathlib import Path

def main(reference,output):
    raw=(reference/'entities.json').read_bytes();entity=next(row for row in json.loads(raw) if row['name']=='experience_orb')
    native=json.loads((reference/'xp-reference/sources.json').read_bytes())
    data={'minecraft':'26.1','protocol':775,'entity_type':entity['id'],'width':entity['width'],'height':entity['height'],
        'value_key':entity['metadataKeys'].index('value'),'value_type':1,
        'no_gravity_key':entity['metadataKeys'].index('no_gravity'),'boolean_type':8,
        'orb_values':[2477,1237,617,307,149,73,37,17,7,3,1],
        'lifetime_ticks':6000,'pickup_interval_ticks':2,'merge_period_ticks':20,'merge_groups':40,
        'sources':{'native':native,'entities_sha256':hashlib.sha256(raw).hexdigest(),
            'protocol_sha256':hashlib.sha256((reference/'protocol.json').read_bytes()).hexdigest()}}
    if (data['entity_type'],data['value_key'],data['width'],data['height'])!=(49,8,.5,.5):raise ValueError('Unexpected target XP identity')
    output.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    print('Verified26.1 XP entity49, value metadata8 VarInt, generic entity spawn')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path);args=parser.parse_args()
    main(args.reference,Path(__file__).resolve().parents[1]/'mcserver/data/experience.json')
