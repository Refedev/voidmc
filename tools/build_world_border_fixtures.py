"""Reproduce protocol-775 border geometry, transition and packet fixtures."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project / 'tools/ExportWorldBorder.java'
    run_probe(minecraft, java, reference, source)
    raw = json.loads((reference / 'native-world-border.json').read_bytes())
    assert len({bytes.fromhex(packet)[0] for packet in raw['frames'].values()}) == 6
    fixtures = raw | {'jar_sha256': JAR_SHA256, 'exporter_sha256': digest(source)}
    output = project / 'tests/data/world_border_native.json'
    output.write_bytes((json.dumps(fixtures, separators=(',', ':')) + '\n').encode())
    print(len(raw['frames']), 'native frames;', len(raw['blocks']), 'block containment cases')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
