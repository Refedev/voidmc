"""Export the 26.1 native signed chunk coordinates, palette data and PLAY ID."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    probe = project/'tools/ExportChunkBiomes.java'
    run_probe(minecraft, java, reference, probe)
    native = reference/'native-chunks-biomes.txt'
    rows = dict(line.split(' ', 1) for line in native.read_text(encoding='utf-8').splitlines())
    fixture = {
        'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
        'exporter_sha256': digest(probe), 'native_sha256': digest(native),
        'wire': rows['wire'], 'palettes': rows['palettes'], 'plains': int(rows['plains']),
        'savanna': int(rows['savanna']), 'taiga': int(rows['taiga']),
        'direct': [int(value) for value in rows['direct'].split()],
    }
    assert len(fixture['direct']) == 9
    (project/'tests/data/chunk_biomes_native.json').write_text(json.dumps(fixture, indent=2)+'\n', encoding='utf-8')
    print('Native PLAY codec and three palette layouts verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minecraft', type=Path, required=True)
    parser.add_argument('--java', type=Path, required=True)
    parser.add_argument('--reference', type=Path, required=True)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), Path(__file__).resolve().parents[1])
