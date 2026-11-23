"""Capture 26.1 random plants and the compact farmland tag from the pinned JAR."""
import argparse
import ast
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import digest, run_probe
from build_shore_fixtures import expand_tag


def build(minecraft, java, reference, project):
    exporter = project/'tools/ExportGrowth.java'
    jar = run_probe(minecraft, java, reference, exporter)
    raw = reference/'native-growth.txt'
    fixture = {'crop': [], 'cane': [], 'farm': []}
    speed = None
    for line in raw.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['speed', value]:
                speed = int(value)
            case ['crop', name, light, moisture, draw, state, *bounds]:
                fixture['crop'].append([name.removeprefix('minecraft:'), int(light), int(moisture),
                                        int(draw), int(state), ast.literal_eval(' '.join(bounds))])
            case ['cane', age, count, blocked, state, above]:
                fixture['cane'].append([int(age), int(count), blocked=='true', int(state), int(above)])
            case ['farm', moisture, wet, planted, state]:
                fixture['farm'].append([int(moisture), int(wet), planted=='true', int(state)])
            case _:
                raise ValueError('unmapped growth row: '+line)
    if tuple(map(len,fixture.values())) != (90,24,30) or speed != 3:
        raise ValueError('incomplete 26.1 growth fixture')
    with ZipFile(jar) as archive:
        soils = expand_tag(archive, 'block', 'minecraft:maintains_farmland')
    metadata = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': digest(jar),
                'native_sha256': digest(raw), 'exporter_sha256': digest(exporter)}
    fixture.update(metadata)
    metadata.update(random_tick_speed=speed, maintains_farmland=soils)
    (project/'mcserver/data/random_growth.json').write_text(json.dumps(metadata, indent=2)+'\n',encoding='utf-8')
    (project/'tests/data/growth_native.json').write_text(json.dumps(fixture, separators=(',',':'))+'\n',encoding='utf-8')
    print('Verified 90 crop ticks, 24 cane ticks, 30 soil ticks and default speed',speed)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(),args.java.resolve(),args.reference.resolve(),args.project.resolve())
