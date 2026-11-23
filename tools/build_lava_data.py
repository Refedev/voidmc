"""Export pinned 26.1 lava rules and the compact lava host mask."""
import argparse
import hashlib
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project/'tools/ExportLava.java'
    run_probe(minecraft, java, reference, source)
    native = reference/'native-lava-cases.txt'
    mask = (reference/'lava-host.bin').read_bytes()
    fixture = {
        'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
        'exporter_sha256': digest(source), 'native_sha256': digest(native),
        'levels': {}, 'environment': {}, 'contact': [], 'ice': [], 'clash': [], 'down': [], 'flow': [],
        'slope': [], 'delay': [],
    }
    for line in native.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['lava-source-default', value]:
                fixture['source_conversion'] = value == 'true'
            case ['state', name, level, state, source, amount, falling]:
                fixture['levels'].setdefault(name, []).append(
                    [int(level), int(state), source == 'true', int(amount), falling == 'true'])
            case ['environment', fast, delay, slope, decay]:
                fixture['environment'][fast] = [int(delay), int(slope), int(decay)]
            case ['contact', level, direction, other, state, spread, fizz]:
                fixture['contact'].append([int(level), direction, int(other), int(state), spread == 'true', int(fizz)])
            case ['ice', direction, state, spread]:
                fixture['ice'].append([direction, int(state), spread == 'true'])
            case ['clash', ice, water, state]:
                fixture['clash'].append([ice, water, int(state)])
            case ['down', old, new, effects]:
                fixture['down'].append([int(old), int(new), json.loads(effects)])
            case ['flow', fast, side, level, state]:
                fixture['flow'].append([fast == 'true', side, int(level), int(state)])
            case ['slope', fast, terrain, directions]:
                fixture['slope'].append([fast == 'true', terrain, int(directions)])
            case ['delay', fast, old, new, above, draw, ticks, calls]:
                fixture['delay'].append([fast == 'true', int(old), int(new), above == 'true',
                                         int(draw), int(ticks), int(calls)])
            case ['host', states, accepted]:
                fixture['states'], fixture['accepted'] = int(states), int(accepted)
            case _:
                raise ValueError('Unexpected native result: '+line)
    assert [len(fixture[key]) for key in ('contact', 'ice', 'clash', 'down', 'flow')] == [72, 6, 20, 3, 64]
    assert len(fixture['slope']) == 8 and len(fixture['delay']) == 40
    assert fixture['states'] == 29873 and len(mask) == (fixture['states']+7)//8
    assert sum(byte.bit_count() for byte in mask) == fixture['accepted']
    assert all([row[0] for row in rows] == list(range(16)) for rows in fixture['levels'].values())
    effects = {effect for _, _, events in fixture['down'] for effect in events}
    assert len(effects) == 1
    data = {k: fixture[k] for k in ('minecraft', 'protocol', 'jar_sha256', 'exporter_sha256',
                                     'native_sha256', 'states', 'environment', 'source_conversion')}
    data['host_sha256'] = hashlib.sha256(mask).hexdigest()
    data['fizz'] = effects.pop()
    directory = project/'mcserver/data'
    (directory/'lava.json').write_text(json.dumps(data, indent=2)+'\n', encoding='utf-8')
    (directory/'lava_host.bin').write_bytes(mask)
    (project/'tests/data/lava_native.json').write_text(json.dumps(fixture, separators=(',', ':'))+'\n', encoding='utf-8')
    print('Native lava cases and', fixture['accepted'], 'of', fixture['states'], 'host block states verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minecraft', type=Path, required=True)
    parser.add_argument('--java', type=Path, required=True)
    parser.add_argument('--reference', type=Path, required=True)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), Path(__file__).resolve().parents[1])
