"""Build compact 26.1 creature data from an installed, pinned client JAR."""
import argparse
from functools import lru_cache
import hashlib
from itertools import groupby
import json
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile

JAR_SHA256 = 'bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
SPECIES = ('sheep', 'pig', 'cow', 'chicken', 'mooshroom')


def digest(path, algorithm='sha256'):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def run_probe(minecraft, java, reference, source):
    version = minecraft/'versions/26.1'
    jar = version/'26.1.jar'
    if digest(jar) != JAR_SHA256:
        raise ValueError('Wrong Minecraft 26.1 artifact')
    manifest = json.loads((version/'26.1.json').read_bytes())
    libraries = []
    for library in manifest['libraries']:
        artifact = library.get('downloads', {}).get('artifact')
        if artifact is None:
            continue
        path = minecraft/'libraries'/artifact['path']
        if not path.exists():
            continue
        if digest(path, 'sha1') != artifact['sha1']:
            raise ValueError('Dependency changed: '+artifact['path'])
        libraries.append(path)
    reference.mkdir(parents=True, exist_ok=True)
    args = ['-Djava.awt.headless=true', '-Xmx512m', '-cp', os.pathsep.join(map(str, (jar, *libraries))),
            str(source), str(reference)]
    argfile = reference/'java.args'
    argfile.write_text('\n'.join('"'+item.replace('\\', '/')+'"' for item in args)+'\n', encoding='utf-8')
    result = subprocess.run([str(java), '@'+str(argfile)], cwd=reference, text=True, encoding='utf-8',
                            capture_output=True, timeout=180)
    (reference/'java.log').write_text(result.stdout+result.stderr, encoding='utf-8')
    if result.returncode:
        raise RuntimeError(result.stderr[-3500:])
    return jar


def build(minecraft, java, reference, project):
    probe = project/'tools/ExportPassiveSpawning.java'
    jar = run_probe(minecraft, java, reference, probe)
    raw = reference/'native-passive.txt'
    species = {name: [] for name in SPECIES}
    colors = {name: [] for name in ('temperate', 'warm', 'cold')}
    placement = []
    category = ()
    members = []
    for line in raw.read_text(encoding='utf-8').splitlines():
        row = line.split()
        match row:
            case ['category', cap, distance, friendly, persistent]:
                category = int(cap), int(distance), friendly == 'true', persistent == 'true'
            case ['member', name]:
                members.append(name)
            case ['type', name, 'MOTION_BLOCKING_NO_LEAVES'] if name in species:
                continue
            case ['floor', name, state]:
                species[name].append(int(state))
            case ['rule', name, floor, light, accepted, supported]:
                placement.append([name, int(floor), int(light), accepted == 'true', supported == 'true'])
            case ['color', climate, draw, common, bound, rare]:
                assert int(draw) == len(colors[climate])
                colors[climate].append([int(common), int(bound), int(rare)])
            case _:
                raise ValueError('Unexpected native result: '+line)
    assert category == (10, 128, True, True)
    assert len(members) == len(set(members)) and set(species).issubset(members)
    assert all(len(states) == 2 for states in species.values())
    assert len(placement) == 240 and all(len(rows) == 100 for rows in colors.values())
    threshold = min(light for _, _, light, accept, _ in placement if accept)
    assert threshold == 9
    assert all(accept == (light >= threshold and floor in species[name]) for name, floor, light, accept, _ in placement)
    assert all(support for _, _, _, _, support in placement)
    masks = [(reference/(name+'.bin')).read_bytes() for name in SPECIES]
    assert all(mask == masks[0] for mask in masks)
    assert len(masks[0]) == (29873+7)//8
    empty_mask = masks[0]

    packed_colors = {}
    for climate, rows in colors.items():
        stop = 0
        packed_colors[climate] = []
        for (common, bound, rare), group in groupby(rows):
            stop += sum(1 for _ in group)
            packed_colors[climate].append([stop, common, bound, rare])

    sources, biomes = {}, {}
    with ZipFile(jar) as archive:
        def resource(path):
            data = archive.read(path)
            sources[path] = hashlib.sha256(data).hexdigest()
            return json.loads(data)

        @lru_cache(maxsize=None)
        def biome_tag(name):
            namespace, path = name.split(':', 1)
            items = resource(f'data/{namespace}/tags/worldgen/biome/{path}.json')['values']
            values = set()
            for item in items:
                if isinstance(item, dict):
                    item = item['id']
                if item.startswith('#'):
                    values.update(biome_tag(item[1:]))
                else:
                    values.add(item)
            return frozenset(values)

        warm = biome_tag('minecraft:spawns_warm_variant_farm_animals')
        cold = biome_tag('minecraft:spawns_cold_variant_farm_animals')
        for path in archive.namelist():
            if not path.startswith('data/minecraft/worldgen/biome/') or not path.endswith('.json'):
                continue
            rows = resource(path).get('spawners', {}).get('creature', ())
            name = 'minecraft:'+path.rsplit('/', 1)[1].removesuffix('.json')
            weighted = []
            stop = 0
            for row in rows:
                stop += row['weight']
                entity = row['type'].removeprefix('minecraft:')
                kind = entity if entity in species else None
                weighted.append([stop, kind, row['minCount'], row['maxCount']])
            if any(row[1] is not None for row in weighted):
                biomes[name] = {'climate': 'warm' if name in warm else 'cold' if name in cold else 'temperate',
                                'weighted': weighted}

        for name in ('animals_spawnable_on', 'mooshrooms_spawnable_on', 'prevent_mob_spawning_inside', 'fire'):
            resource(f'data/minecraft/tags/block/{name}.json')
        for path in ('world/entity/SpawnPlacements', 'world/entity/SpawnPlacementTypes$1', 'world/entity/MobCategory',
                     'world/entity/animal/Animal', 'world/entity/animal/cow/MushroomCow',
                     'world/entity/animal/sheep/SheepColorSpawnRules', 'world/level/NaturalSpawner',
                     'world/level/lighting/LevelLightEngine', 'world/level/BlockAndLightGetter'):
            name = 'net/minecraft/'+path+'.class'
            sources[name] = hashlib.sha256(archive.read(name)).hexdigest()
    assert biomes
    assert all(0 < low <= high <= 16 for row in biomes.values() for _, name, low, high in row['weighted'] if name)
    metadata = {'minecraft': '26.1', 'protocol': 775, 'states': 29873, 'client_jar_sha256': JAR_SHA256,
                'probe_sha256': digest(probe), 'native_sha256': digest(raw), 'sources': sources,
                'category_cap': category[0], 'category_members': members,
                'despawn_distance': category[1], 'min_light': threshold,
                'floor': species, 'empty_sha256': hashlib.sha256(empty_mask).hexdigest(),
                'biomes': biomes}
    (project/'mcserver/data/passive_spawning.json').write_text(json.dumps(metadata, indent=2)+'\n', encoding='utf-8')
    (project/'mcserver/data/passive_spawn_open.bin').write_bytes(empty_mask)
    colors_data = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
                   'native_sha256': metadata['native_sha256'], 'climates': packed_colors}
    (project/'mcserver/data/sheep_spawn_colors.json').write_text(
        json.dumps(colors_data, separators=(',', ':'))+'\n', encoding='utf-8')
    fixture = {'jar': JAR_SHA256, 'native_sha256': digest(raw), 'placement': placement, 'colors': colors}
    (project/'tests/data/passive_spawning_native.json').write_text(json.dumps(fixture, separators=(',', ':'))+'\n', encoding='utf-8')
    print(f'Native output: {len(placement)} placement cases, 300 first color draws, {len(biomes)} eligible biomes, {len(empty_mask)} mask bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--minecraft', required=True, type=Path)
    parser.add_argument('--java', required=True, type=Path)
    parser.add_argument('--reference', required=True, type=Path)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), Path(__file__).resolve().parents[1])
