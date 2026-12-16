"""Export Java 26.1 aquatic state IDs, fluid presence, source status and block light."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java):
    project = Path(__file__).resolve().parents[1]
    source = project / 'tools/ExportAquatic.java'
    with TemporaryDirectory() as tmp:
        reference = Path(tmp)
        (reference / source.name).write_bytes(source.read_bytes())
        run_probe(minecraft, java, reference, Path(source.name))
        states = json.loads((reference / 'native-aquatic.json').read_bytes())
    if len(states) != 27:
        raise ValueError(f'unexpected number of aquatic states: {len(states)}')
    fixture = dict(jar_sha256=JAR_SHA256, exporter_sha256=digest(source), states=states)
    target = project / 'tests/data/aquatic_native.json'
    target.write_bytes((json.dumps(fixture, sort_keys=True, separators=(',', ':')) + '\n').encode())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve())
