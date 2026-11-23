"""Build 26.1 player entity/metadata IDs from minecraft-data (development only).

python tools/build_visibility_data.py /path/to/minecraft-data/data/pc/26.1
Optional --aux-directory records hashes of locally retained Minestom Java references.
"""
import argparse
import hashlib
import json
from pathlib import Path


AUX_REVISION = '0b55f3c1759dcbb5bbcec01a0a3354dd0938b379'


def build(source, output, auxiliary=None):
    protocol = json.loads((source/'protocol.json').read_text(encoding='utf-8'))
    entities = json.loads((source/'entities.json').read_text(encoding='utf-8'))
    player = next(entity for entity in entities if entity['name'] == 'player')
    mappings = protocol['types']['entityMetadataEntry'][1][1]['type'][1]['mappings']
    keys = ('shared_flags', 'pose', 'player_main_hand', 'player_mode_customisation','health')
    metadata = {
        'version': '26.1', 'protocol': 775, 'player_entity_id': player['id'],
        'metadata_keys': {key: player['metadataKeys'].index(key) for key in keys},
        'metadata_types': {value: int(key) for key, value in mappings.items()
                           if value in ('byte', 'pose', 'humanoid_arm','float')},
        'dying_pose': 7,  # DYING in the pinned EntityPose.java below
        'sources': {name: hashlib.sha256((source/name).read_bytes()).hexdigest()
                    for name in ('entities.json', 'protocol.json')},
        'source_url': 'https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1',
        'auxiliary_revision': 'Minestom/Minestom 2026.05.17c-26.1.1 / ' + AUX_REVISION,
        'auxiliary_sources': {},
    }
    if auxiliary is not None:
        for name in ('EntityPose.java', 'MetadataDef.java', 'EquipmentSlot.java', 'EntityAnimationPacket.java'):
            metadata['auxiliary_sources'][name] = hashlib.sha256((auxiliary/name).read_bytes()).hexdigest()
    output.mkdir(parents=True, exist_ok=True)
    (output/'visibility.json').write_text(json.dumps(metadata, indent=2)+'\n', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('--aux-directory', type=Path)
    args = parser.parse_args()
    build(args.source, Path(__file__).resolve().parents[1]/'mcserver/data', args.aux_directory)
