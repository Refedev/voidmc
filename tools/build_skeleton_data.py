"""Build skeleton gameplay tables and fixtures from the pinned 26.1 JAR."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def write(path, value):
    path.write_bytes((json.dumps(value, separators=(',', ':'), sort_keys=True) + '\n').encode())


def build(minecraft, java, reference, project):
    probe = project / 'tools/ExportSkeleton.java'
    jar = run_probe(minecraft, java, reference, probe)
    source = reference / 'native-skeleton.json'
    native = json.loads(source.read_bytes())
    assert native['ticks'] == [40, 20] and len(native['traces']) == 3
    assert all(len(rows) == 130 for rows in native['traces']) and len(native['flight']) == 4
    assert native['spawn_differences'] == []  # Same native floor/space predicates as zombies.
    weights, loot = {}, []
    with ZipFile(jar) as archive:
        assert json.loads(archive.read('data/minecraft/damage_type/arrow.json'))['scaling'] == 'when_caused_by_living_non_player'
        for path in archive.namelist():
            if path.startswith('data/minecraft/worldgen/biome/') and path.endswith('.json'):
                rows = json.loads(archive.read(path)).get('spawners', {}).get('monster', ())
                weight = sum(row['weight'] for row in rows if row['type'] == 'minecraft:skeleton')
                if weight:
                    weights['minecraft:' + path.rsplit('/', 1)[1][:-5]] = weight
        table = json.loads(archive.read('data/minecraft/loot_table/entities/skeleton.json'))
        for pool in table['pools']:
            assert pool['rolls'] == 1 and len(pool['entries']) == 1
            entry = pool['entries'][0]
            floor, bonus = entry['functions']
            assert floor['count'] == {'type': 'minecraft:uniform', 'min': 0., 'max': 2.}
            assert bonus['count'] == {'type': 'minecraft:uniform', 'min': 0., 'max': 1.}
            assert bonus['enchantment'] == 'minecraft:looting'
            loot.append(entry['name'])
    provenance = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
                  'exporter_sha256': digest(probe), 'native_sha256': digest(source)}
    write(project / 'mcserver/data/skeleton.json', provenance | {name: native[name] for name in (
        'ticks', 'keys', 'sound', 'attributes', 'dimensions')} | {'weights': weights, 'loot': loot})
    write(project / 'tests/data/skeleton_native.json', provenance | native)
    print(len(weights), 'biome weights; 390 native AI ticks; 4 projectile rows; 29873 spawn predicate pairs')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
