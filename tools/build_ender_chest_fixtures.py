"""Reproduce the pinned 26.1 personal chest and chunk block entity records."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project / 'tools/ExportEnderChests.java'
    jar = run_probe(minecraft, java, reference, source)
    raw = json.loads((reference / 'native-ender-chests.json').read_bytes())
    with ZipFile(jar) as archive:
        loot = json.loads(archive.read('data/minecraft/loot_table/blocks/ender_chest.json'))
    silk, plain = loot['pools'][0]['entries'][0]['children']
    assert silk['conditions'][0]['predicate']['predicates']['minecraft:enchantments'][0] == {
        'enchantments': 'minecraft:silk_touch', 'levels': {'min': 1}}
    raw['loot'] = {'silk_touch': silk['name'], 'ordinary': [plain['name'], int(plain['functions'][0]['count'])]}
    runtime = {'chest_entity_types': {name: row['type_id'] for name, row in raw['rows'].items()},
               'ender_block_id': raw['rows']['ender_chest']['block_id'],
               'lid_event': raw['lid_event'], 'title': raw['title'],
               'statistic': raw['statistic'], 'sounds': [s[0] for s in reversed(raw['sounds'])]}
    fixtures = raw | {'jar_sha256': JAR_SHA256, 'exporter_sha256': digest(source)}
    for path, value in (('mcserver/data/ender_chests.json', runtime), ('tests/data/ender_chests_native.json', fixtures)):
        (project / path).write_bytes((json.dumps(value, separators=(',', ':'), sort_keys=True) + '\n').encode())
    print(len(raw['rows']), 'native block entity rows;', len(raw['placement']), 'placement cases')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
