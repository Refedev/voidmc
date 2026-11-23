"""Verify 26.1 shoreline block IDs and capture native plant support tests."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import digest, run_probe


def expand_tag(jar, kind, name):
    namespace, key = name.split(':', 1)
    tag = json.loads(jar.read(f'data/{namespace}/tags/{kind}/{key}.json'))
    values = set()
    for entry in tag['values']:
        value = entry if isinstance(entry, str) else entry['id']
        if value.startswith('#'):
            values.update(expand_tag(jar, kind, value[1:]))
        else:
            values.add(value.removeprefix('minecraft:'))
    return sorted(values)


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportShorePlants.java'
    jar = run_probe(minecraft, java, reference, exporter)
    raw = reference / 'native-shore-plants.txt'
    plants, grounds, cases = {}, {}, []
    for line in raw.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['plant', name, state, light, 'true']:
                plants[name.removeprefix('minecraft:')] = [int(state), int(light)]
            case ['material', name, state]:
                grounds[name.removeprefix('minecraft:')] = int(state)
            case ['survive', plant, ground, adjacent, flooded, allowed]:
                cases.append([int(plant), int(ground), int(adjacent), flooded == 'true', allowed == 'true'])
            case _:
                raise ValueError('unmapped shoreline probe row: ' + line)
    if len(plants) != 5 or len(grounds) != 5 or len(cases) != 720:
        raise ValueError('incomplete shoreline probe corpus')
    worldgen = json.loads((project / 'mcserver/data/worldgen.json').read_bytes())['materials']
    ids = dict(grounds, **{name: state for name, (state, _) in plants.items()})
    if any(worldgen[name] != state for name, state in ids.items()):
        raise ValueError('shoreline state ID differs from native 26.1')
    data = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': digest(jar),
            'exporter_sha256': digest(exporter), 'native_sha256': digest(raw),
            'plants': plants, 'grounds': grounds, 'support': cases}
    gameplay = reference / 'native-shore-gameplay.txt'
    updates, items, neighbors, flow_hosts = [], [], [], []
    for line in gameplay.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['item', item, name, *result]:
                items.append([int(item), name, *result])
            case ['update', state, supported, result, delay]:
                updates.append([int(state), supported == 'true', int(result), int(delay)])
            case ['notify', x, y, z]:
                neighbors.append([int(x), int(y), int(z)])
            case ['fluid_mask', checksum]:
                data['native_fluid_mask_sha256'] = checksum
            case ['flow_host', state, water, lava]:
                flow_hosts.append([int(state), water == 'true', lava == 'true'])
            case _:
                raise ValueError('unmapped native gameplay row: ' + line)
    if (len(updates), len(items), len(neighbors), len(flow_hosts)) != (10, 3, 6, 5):
        raise ValueError('incomplete native gameplay fixture')
    with ZipFile(jar) as archive:
        tags = {key: expand_tag(archive, 'block', 'minecraft:'+key) for key in (
            'supports_sugar_cane', 'supports_sugar_cane_adjacently',
            'supports_lily_pad', 'supports_vegetation')}
    data.update(tags=tags, items=items, updates=updates, neighbors=neighbors, flow_hosts=flow_hosts,
                gameplay_sha256=digest(gameplay))
    (project / 'tests/data/shore_native.json').write_text(
        json.dumps(data, separators=(',', ':')) + '\n', encoding='utf-8')
    print(f'Verified {len(ids)} native block IDs and {len(cases)} native support cases')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
