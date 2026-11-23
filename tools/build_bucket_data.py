"""Export compact, reproducible bucket data from the pinned 26.1 client JAR."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportBuckets.java'
    jar = run_probe(minecraft, java, reference, exporter)
    native = reference / 'native-bucket-cases.txt'
    target_file = reference / 'bucket-targets.bin'
    targets = target_file.read_bytes()
    count, *tallies = map(int, (reference / 'bucket-targets.txt').read_text().split())
    if len(targets) != (count + 1) // 2 or len(tallies) != 6 or sum(tallies[:4]) != count:
        raise ValueError('invalid native bucket target table')

    default, *lines = native.read_text(encoding='utf-8').splitlines()
    if default != 'default false' or len(lines) != 80:
        raise ValueError('unexpected 26.1 bucket reference cases')
    sounds = {}

    def profile(line, key=None):
        name, category, volume, pitch, distance = line.split()
        sound = [name, int(category), float(volume), float(distance)]
        if sounds.setdefault(key or name, sound) != sound:
            raise ValueError('bucket sound changed across equivalent inputs')
        return [*sound[:3], float(pitch), sound[3]]

    cases = []
    for line in lines:
        values, *audio = line.split(' | ')
        hot, kind, before, fallback, accepted, after, above, writes, ticks, events, particles, particle = values.split()
        case = [hot == 'true', kind, int(before), fallback == 'true', accepted == 'true',
                *map(int, (after, above, writes, ticks, events, particles)), None if particle == '-' else particle]
        if case[4]:
            key = 'evaporate' if case[0] and kind == 'water' else kind
            case.append([*[profile(extra) for extra in audio[:-1]], profile(audio[-1], key)])
        elif audio:
            raise ValueError('failed bucket action made a sound')
        cases.append(case)

    dimensions = {}
    attribute = 'minecraft:gameplay/water_evaporates'
    with ZipFile(jar) as archive:
        for name in archive.namelist():
            if name.startswith('data/minecraft/dimension_type/') and name.endswith('.json'):
                attributes = json.loads(archive.read(name)).get('attributes', {})
                dimensions['minecraft:' + Path(name).stem] = attributes.get(attribute, False)
            elif name.startswith('data/minecraft/worldgen/biome/') and name.endswith('.json'):
                if attribute in json.loads(archive.read(name)).get('attributes', {}):
                    raise ValueError('biome overrides bucket evaporation')

    overrides = {}
    override_file = reference / 'bucket-overrides.txt'
    for row in override_file.read_text().splitlines():
        states, extra, regular = row.split(' | ')
        before, after = map(int, states.split())
        profile(regular, 'water')
        overrides[before] = [after, profile(extra)[0]]
    rays = reference / 'bucket-rays.txt'
    ray_cases = []
    for row in rays.read_text().splitlines():
        height, x, y, z, face = row.split()
        ray_cases.append([float(height), [int(x), int(y), int(z)], face])
    if len(ray_cases) != 2:
        raise ValueError('missing native bucket rays')
    metadata = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': digest(jar),
                'exporter_sha256': digest(exporter), 'native_sha256': digest(native),
                'targets_sha256': digest(target_file), 'overrides_sha256': digest(override_file),
                'states': count, 'sounds': sounds, 'water_overrides': overrides}
    (project / 'mcserver/data/bucket_targets.bin').write_bytes(targets)
    (project / 'mcserver/data/buckets.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
    fixture = dict(metadata, dimensions=dimensions, tallies=tallies, cases=cases,
                   rays=ray_cases, rays_sha256=digest(rays))
    (project / 'tests/data/buckets_native.json').write_text(
        json.dumps(fixture, separators=(',', ':')) + '\n', encoding='utf-8')
    print(f'Verified {len(cases)} native cases and {count} states per target mode ({len(targets)} bytes)')
    print(f'Target results: water {tallies[:4]}, lava accepted {tallies[4]}, water containers {tallies[5]}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
