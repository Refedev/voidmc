"""Reproduce weather flags, float ramps and play frames using Minecraft 26.1."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project / 'tools/ExportWeather.java'
    run_probe(minecraft, java, reference, source)
    raw = json.loads((reference / 'native-weather.json').read_bytes())
    assert {bytes.fromhex(frame)[0] for frame in raw['commands'].values()} == {0x26}
    fixture = raw | {'jar_sha256': JAR_SHA256, 'exporter_sha256': digest(source)}
    path = project / 'tests/data/weather_native.json'
    path.write_bytes((json.dumps(fixture, separators=(',', ':'), sort_keys=True) + '\n').encode())
    print(sum(len(raw[name]) for name in ('up', 'down', 'dry_thunder')), 'native weather samples')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
