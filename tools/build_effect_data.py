"""Extract exact metadata keys and damage tags for the optional effect policy."""
import argparse
import hashlib,json,re,tarfile
from pathlib import Path


def main():
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path)
    parser.add_argument('--output',type=Path,default=Path('mcserver/data/effects.json'));args=parser.parse_args()
    root=args.reference;raw=(root/'entities.json').read_bytes();player=next(e for e in json.loads(raw) if e['name']=='player')
    effect_raw=(root/'crafting-reference/effects.json').read_bytes()
    ids={re.sub(r'(?<!^)(?=[A-Z])','_',row['name']).lower():row['id'] for row in json.loads(effect_raw)}
    archive=root/'survival-reference/26.1-data.tar.gz';tags={}
    with tarfile.open(archive,'r:gz') as source:
        for member in source.getmembers():
            if '/tags/damage_type/' in member.name and member.name.endswith('.json'):
                name=member.name.rsplit('/tags/damage_type/',1)[1][:-5]
                tags[name]=json.load(source.extractfile(member))['values']
    def resolve(name,trail=()):
        if name in trail:raise ValueError('recursive damage tag')
        result=set()
        for value in tags[name]:
            if isinstance(value,dict):value=value['id']
            if value.startswith('#'):result.update(resolve(value.removeprefix('#minecraft:'),trail+(name,)))
            else:result.add(value)
        return sorted(result)
    selected={name:resolve(name) for name in ('bypasses_effects','bypasses_resistance','is_fire')}
    result={'format':1,'version':'26.1','protocol':775,'ids':ids,
        'living_flags_key':player['metadataKeys'].index('living_entity_flags'),
        'absorption_key':player['metadataKeys'].index('player_absorption'),'damage_tags':selected,
        'sources':{'entities':hashlib.sha256(raw).hexdigest(),'effects':hashlib.sha256(effect_raw).hexdigest(),
                   'native_data':hashlib.sha256(archive.read_bytes()).hexdigest()},
        'urls':['https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1','https://github.com/misode/mcmeta/tree/26.1-data/data/minecraft/tags/damage_type']}
    args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print({name:values for name,values in selected.items()});print('metadata keys',result['living_flags_key'],result['absorption_key'])


if __name__=='__main__':main()
