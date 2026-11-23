"""Compile farm variant selectors and dye-mixing results from the pinned 26.1 JAR."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project/'tools/ExportFarmVariants.java'
    jar = run_probe(minecraft, java, reference, source)
    native = reference/'native-variants.txt'
    fields, wire, climates, recipes, mix = {}, [], [], [], []
    defaults, inheritance = {}, []
    for line in native.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['field', kind, key, serializer, registry]:
                fields[kind] = {'key': int(key), 'serializer': int(serializer), 'registry': registry}
            case ['wire', kind, variant, index, binary]:
                wire.append([kind, variant, int(index), binary])
            case ['climate', kind, climate, actual]:
                climates.append([kind, climate, actual])
            case ['default', kind, variant]:
                defaults[kind] = variant
            case ['inherit', kind, left, right, draw, result]:
                inheritance.append([kind, left, right, draw == 'true', result])
            case ['recipe', path]:
                recipes.append(path)
            case ['mix', first, second, draw, result, calls]:
                mix.append([int(first), int(second), draw == 'true', int(result), int(calls)])
            case _:
                raise ValueError('Unexpected native result: '+line)
    assert set(fields) == {'pig', 'cow', 'chicken'} and len(wire) == len(climates) == 9 and len(mix) == 512
    assert all(climate == actual for kind, climate, actual in climates)
    assert defaults == {kind: 'temperate' for kind in fields}
    assert len(inheritance) == 54 and all(result == (a if draw else b) for _, a, b, draw, result in inheritance)
    assert all(len(bytes.fromhex(binary)) == 3 for _, _, _, binary in wire)
    registry_file = project/'mcserver/data/registries.json'
    registries = {row['id']: [entry['key'] for entry in row['entries']]
                  for row in json.loads(registry_file.read_bytes())['registries']}
    for kind, variant, index, binary in wire:
        spec = fields[kind]
        assert registries[spec['registry']][index] == 'minecraft:'+variant
        assert bytes.fromhex(binary) == bytes((spec['key'], spec['serializer'], index))
    colors = bytearray([255] * 256)
    pairs = {}
    for first, second, draw, result, calls in mix:
        assert (first, second, draw) not in pairs
        pairs[first, second, draw] = result, calls
    for first in range(16):
        for second in range(16):
            chosen_first, calls_first = pairs[first, second, True]
            chosen_second, calls_second = pairs[first, second, False]
            if calls_first == calls_second == 0:
                assert chosen_first == chosen_second
                colors[first*16+second] = chosen_first
            else:
                assert (chosen_first, calls_first, chosen_second, calls_second) == (first, 1, second, 1)
    assert any(color != 255 for color in colors)

    sources = {}
    with ZipFile(jar) as archive:
        def resource(path):
            raw = archive.read(path)
            sources[path] = hashlib.sha256(raw).hexdigest()
            return json.loads(raw)

        def biome_tag(key, active=()):
            if key in active:
                raise ValueError('Cyclic biome tags')
            namespace, name = key.split(':', 1)
            values = set()
            for value in resource(f'data/{namespace}/tags/worldgen/biome/{name}.json')['values']:
                if isinstance(value, dict):
                    value = value['id']
                values.update(biome_tag(value[1:], (*active, key)) if value.startswith('#') else (value,))
            return values

        tags = {climate: 'minecraft:spawns_'+climate+'_variant_farm_animals' for climate in ('cold', 'warm')}
        biomes = {climate: sorted(biome_tag(key)) for climate, key in tags.items()}
        assert not set(biomes['cold']).intersection(biomes['warm'])
        for kind, variant, _, _ in wire:
            registry = fields[kind]['registry'].split(':', 1)[1]
            conditions = resource(f'data/minecraft/{registry}/{variant}.json')['spawn_conditions']
            desired = ([{'priority': 0}] if variant == 'temperate' else
                       [{'priority': 1, 'condition': {'type': 'minecraft:biome', 'biomes': '#'+tags[variant]}}])
            assert conditions == desired
        for path in recipes:
            resource(path)
        for cls in ('network/syncher/EntityDataSerializers', 'network/syncher/SynchedEntityData$DataValue',
                    'world/entity/variant/VariantUtils', 'world/entity/animal/cow/Cow', 'world/entity/animal/pig/Pig',
                    'world/entity/animal/chicken/Chicken', 'world/entity/animal/sheep/Sheep',
                    'world/item/SpawnEggItem', 'world/item/DyeColor', 'world/item/crafting/RecipeManager'):
            name = 'net/minecraft/'+cls+'.class'
            sources[name] = hashlib.sha256(archive.read(name)).hexdigest()
    header = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
              'native_sha256': digest(native), 'exporter_sha256': digest(source)}
    metadata = dict(header, fields=fields, biomes=biomes, sheep_mix=colors.hex(), sources=sources)
    fixture = dict(header, wire=wire, climates=climates, defaults=defaults, inheritance=inheritance, mix=mix)
    (project/'mcserver/data/farm_variants.json').write_text(json.dumps(metadata, indent=2)+'\n', encoding='utf-8')
    (project/'tests/data/farm_variants_native.json').write_text(json.dumps(fixture, separators=(',', ':'))+'\n', encoding='utf-8')
    count = sum(color != 255 for color in colors)
    print(f'Native output: {len(wire)} encodings, {len(climates)} selections, {len(inheritance)} inheritance cases, '
          f'{len(mix)} color cases, {count} ordered mixes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--minecraft', required=True, type=Path)
    parser.add_argument('--java', required=True, type=Path)
    parser.add_argument('--reference', required=True, type=Path)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), Path(__file__).resolve().parents[1])
