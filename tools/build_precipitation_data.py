"""Regenerate 26.1 precipitation tables and native fixtures from the pinned JAR."""
import argparse
import hashlib
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def write(path, value):
    path.write_bytes((json.dumps(value, separators=(',', ':'), sort_keys=True) + '\n').encode())


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportPrecipitation.java'
    run_probe(minecraft, java, reference, exporter)
    native = reference / 'native-precipitation.json'
    source = json.loads(native.read_bytes())
    flags = (reference / 'native-precipitation-flags.bin').read_bytes()
    assert len(flags) == 29873 and max(flags) < 8
    assert len(source['samples']) == 188
    assert all(bounds == [48] * speed and count == (speed if draw == 0 else 0)
               for speed, draw, count, bounds in source['cadence'])
    packed = bytes(flags[i] | (flags[i+1] << 4 if i+1 < len(flags) else 0) for i in range(0, len(flags), 2))
    stamp = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
             'exporter_sha256': digest(exporter), 'native_sha256': digest(native)}
    data = project / 'mcserver/data'
    (data / 'precipitation_flags.bin').write_bytes(packed)
    write(data / 'precipitation.json', stamp | {
        'ice': source['ice'], 'snow': source['snow'], 'snowy_blocks': source['snowy_blocks'],
        'flags_sha256': hashlib.sha256(packed).hexdigest(), 'attempt_bound': 48,
    })
    write(project / 'tests/data/precipitation_native.json', stamp | source)
    print(len(source['samples']), 'native column outcomes;', len(source['cadence']), 'tick sampling cases')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
