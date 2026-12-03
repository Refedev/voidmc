"""Derive explosion and creeper tables from the pinned Java 26.1 artifact."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def write(path, value):
    path.write_bytes((json.dumps(value, separators=(',', ':'), sort_keys=True) + '\n').encode())


def build(minecraft, java, reference, project):
    probe = project / 'tools/ExportCreeperBlast.java'
    jar = run_probe(minecraft, java, reference, probe)
    source = reference / 'native-creeper-blast.json'
    flags = reference / 'blast-resistance.bin'
    data = json.loads(source.read_bytes())
    assert len(flags.read_bytes()) == 29873 and data['spawn_differences'] == []
    assert data['fuse_ticks'] == 30 and data['radius'] == 3
    assert len(data['rays']) == 6 and len(data['impacts']) == 12 and len(data['goal']) == 16
    weights = {}
    with ZipFile(jar) as archive:
        igniters = json.loads(archive.read('data/minecraft/tags/item/creeper_igniters.json'))['values']
        assert set(igniters) == {'minecraft:flint_and_steel', 'minecraft:fire_charge'}
        drop = json.loads(archive.read('data/minecraft/loot_table/entities/creeper.json'))['pools'][0]['entries'][0]
        assert drop['name'] == 'minecraft:gunpowder'
        assert drop['functions'][0]['count'] == {'type': 'minecraft:uniform', 'min': 0., 'max': 2.}
        for path in archive.namelist():
            if path.startswith('data/minecraft/worldgen/biome/') and path.endswith('.json'):
                rows = json.loads(archive.read(path)).get('spawners', {}).get('monster', ())
                weight = sum(row['weight'] for row in rows if row['type'] == 'minecraft:creeper')
                if weight:
                    weights['minecraft:' + path.rsplit('/', 1)[1][:-5]] = weight
        for name in ('explosion', 'player_explosion'):
            damage = json.loads(archive.read(f'data/minecraft/damage_type/{name}.json'))
            assert damage['scaling'] == 'always', damage
    provenance = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
                  'exporter_sha256': digest(probe), 'native_sha256': digest(source),
                  'resistance_sha256': digest(flags)}
    write(project / 'mcserver/data/creeper_blast.json', provenance | {name: data[name] for name in (
        'keys', 'fuse_ticks', 'radius', 'attributes', 'dimensions', 'particles', 'cloud', 'sound_holder',
        'prime_sound', 'attenuation')} | {'weights': weights, 'igniters': igniters})
    (project / 'mcserver/data/blast_resistance.bin').write_bytes(flags.read_bytes())
    write(project / 'tests/data/creeper_blast_native.json', provenance | data)
    print(len(weights), 'biome weights;', len(data['attenuation']), 'resistance levels; 6 blast ray sets; 12 exposure samples')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
