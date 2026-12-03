"""Export protocol-775 chest placement cases and native lid packet fixtures."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project / 'tools/ExportDoubleChests.java'
    run_probe(minecraft, java, reference, source)
    raw = json.loads((reference / 'native-double-chests.json').read_bytes())
    assert raw['leading_type'] == 'right'
    codecs = {bytes.fromhex(packet)[0] for _, _, _, packet in raw['frames']}
    assert len(raw['blocks']) == 10 and len(raw['placements']) == 264 and len(codecs) == 1
    fixtures = raw | {'packet_id': codecs.pop(), 'jar_sha256': JAR_SHA256, 'exporter_sha256': digest(source)}
    runtime = {'block_event': raw['block_event'], 'blocks': {
        name: {key: row[key] for key in ('id', 'sounds')} for name, row in raw['blocks'].items()
    }}
    for path, value in (('mcserver/data/chests.json', runtime), ('tests/data/double_chests_native.json', fixtures)):
        (project / path).write_bytes((json.dumps(value, separators=(',', ':')) + '\n').encode('utf-8'))
    print(len(raw['placements']), 'placement cases;', len(raw['frames']), 'native lid packets')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
