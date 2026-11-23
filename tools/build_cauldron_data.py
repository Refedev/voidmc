"""Build 26.1 cauldron exchanges and potion fixtures with the pinned client JAR."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import digest, run_probe


def metadata(path):
    values = {'potions': {}, 'inputs': {}, 'states': {}, 'codec': {}}
    for line in path.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['component' | 'effects' as name, value]:
                values[name] = int(value)
            case ['potion', identity, name]:
                values['potions'][int(identity)] = name
            case ['item', index, identity, name, count]:
                values['inputs'][int(index)] = [int(identity), name, int(count)]
            case ['state', identity, name, level, 'true']:
                values['states'][int(identity)] = [name, int(level)]
            case ['codec', name, water, payload, trusted, untrusted]:
                values['codec'][name] = [water == 'true', payload, trusted, untrusted]
            case ['canonical', source, result]:
                values['canonical'] = [source, result]
            case ['lava', low, high]:
                values['lava'] = [int(low), int(high)]
            case _:
                raise ValueError('unexpected native cauldron metadata: ' + line)
    return values


def native_cases(path):
    cases = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        fields = line.split()
        hot, submerged, creative = (value == 'true' for value in fields[:3])
        old, index = map(int, fields[3:5])
        outcome, changed, hand, count, product, amount, writes, events = fields[5:13]
        if outcome == 'success':
            name, category, volume, pitch, distance, source = fields[13:]
            if source != 'true':
                raise ValueError('cauldron audio unexpectedly excludes the actor')
            sound = [name, int(category), float(volume), float(pitch), float(distance)]
        elif fields[13:] == ['-'] and outcome in ('consume', 'TryEmptyHandInteraction'):
            sound = None
        else:
            raise ValueError('unexpected native cauldron outcome: ' + line)
        key = hot, submerged, creative, old, index
        if key in cases:
            raise ValueError('duplicate native cauldron case')
        cases[key] = [outcome, int(changed), hand, int(count), product, int(amount), int(writes), int(events), sound]
    return cases


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportCauldrons.java'
    jar = run_probe(minecraft, java, reference, exporter)
    raw = reference / 'native-cauldron-cases.txt'
    catalog = reference / 'cauldron-metadata.txt'
    water = reference / 'cauldron-water.bin'
    values = metadata(catalog)
    cases = native_cases(raw)
    if len(cases) != 832 or len(values['states']) != 8 or len(values['inputs']) != 13:
        raise ValueError('incomplete native cauldron corpus')
    if any(result != cases[(False, *key[1:])] for key, result in cases.items() if key[0]):
        raise ValueError('native cauldron outcomes depend on the dimension heat attribute')

    # Existing shared fluid flags can recognize the exact native WATER tag
    # without an additional runtime copy of the bitset.
    flags = (project / 'mcserver/data/block_flags.bin').read_bytes()
    mask = water.read_bytes()
    low, high = values['lava']
    if len(mask) != (len(flags) + 7) // 8 or any(
            bool(flag & 1 and not low <= state <= high) != bool(mask[state >> 3] & (1 << (state & 7)))
            for state, flag in enumerate(flags)):
        raise ValueError('existing fluid flags do not match the native water tag')

    inputs = values['inputs']
    identities = {name: identity for identity, name, _ in inputs.values()}
    sounds = []
    exchanges = []
    for state in sorted(values['states']):
        for index in (0, 2, 3, 4, 5, 7):
            outcome, changed, item, count, bag, _, writes, events, sound = cases[(False, False, False, state, index)]
            if outcome != 'success':
                continue
            wet = cases[(False, True, False, state, index)]
            if count != 1 or bag != '-' or writes != 1 or events != (2 if index == 5 else 1):
                raise ValueError('unexpected native single-item exchange')
            if wet[0] != 'consume' and wet != cases[(False, False, False, state, index)]:
                raise ValueError('unmapped submerged exchange')
            if sound not in sounds:
                sounds.append(sound)
            exchanges.append([state, inputs[index][0], changed, identities[item], sounds.index(sound), wet[0] == 'consume'])

    sources = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': digest(jar),
               'exporter_sha256': digest(exporter), 'native_sha256': digest(raw), 'metadata_sha256': digest(catalog),
               'water_sha256': digest(water)}
    potions = values['potions']
    potion_names = [potions[index] for index in range(len(potions))]
    if values['component'] != 51 or potion_names[0] != 'minecraft:water':
        raise ValueError('unexpected 26.1 potion registry')
    runtime_potions = dict(sources, component=values['component'], effects=values['effects'], names=potion_names)
    runtime_cauldron = dict(sources, exchange=exchanges, sounds=sounds, potion_item=identities['minecraft:potion'])

    (project / 'mcserver/data/potions.json').write_text(json.dumps(runtime_potions, indent=2) + '\n', encoding='utf-8')
    (project / 'mcserver/data/cauldrons.json').write_text(json.dumps(runtime_cauldron, indent=2) + '\n', encoding='utf-8')
    fixture = dict(values, sources=sources, cases=[list(key) + result for key, result in cases.items()])
    (project / 'tests/data/cauldrons_native.json').write_text(json.dumps(fixture, separators=(',', ':')) + '\n', encoding='utf-8')
    print(f'Verified {len(cases)} native cases, {len(exchanges)} exchanges, {len(potions)} potions and {len(flags)} fluid flags')
    print('Canonical hidden effect:', *values['canonical'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
