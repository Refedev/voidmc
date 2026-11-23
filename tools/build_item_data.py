"""Build optional item-entity metadata from local target data and wire references."""
import argparse
import hashlib
import json
from pathlib import Path


def build(source,output):
    protocol=json.loads((source/'protocol.json').read_text(encoding='utf-8'))
    entity=next(e for e in json.loads((source/'entities.json').read_text(encoding='utf-8')) if e['name']=='item')
    mapping=protocol['types']['entityMetadataEntry'][1][1]['type'][1]['mappings']
    metadata={'version':'26.1','protocol':775,'entity_type':entity['id'],
        'width':entity['width'],'height':entity['height'],
        'metadata_keys':{name:entity['metadataKeys'].index(name) for name in ('item','no_gravity')},
        'metadata_types':{name:int(key) for key,name in mapping.items() if name in ('item_stack','boolean')},
        'sources':{name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in ('protocol.json','entities.json')},
        'source_url':'https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1',
        'vector_sources':{name:hashlib.sha256((source/'item-reference'/name).read_bytes()).hexdigest()
                          for name in ('lpVec3.js','NetworkBufferTypeImpl.java')},
        'vector_urls':['https://github.com/PrismarineJS/node-minecraft-protocol/blob/master/src/datatypes/lpVec3.js',
            'https://github.com/Minestom/Minestom/blob/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server/network/NetworkBufferTypeImpl.java']}
    output.write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);args=parser.parse_args()
    build(args.source,Path(__file__).resolve().parents[1]/'mcserver/data/item_entities.json')
