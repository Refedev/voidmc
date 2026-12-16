"""Regenerate End gateway samples with the pinned local Minecraft Java 26.1 JAR."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java):
    project = Path(__file__).resolve().parents[1]
    source = project / 'tools/ExportEndGateway.java'
    with TemporaryDirectory() as tmp:
        reference = Path(tmp)
        (reference / source.name).write_bytes(source.read_bytes())
        run_probe(minecraft, java, reference, Path(source.name))
        data = json.loads((reference / 'end-gateway.json').read_bytes())
    data.update(jar_sha256=JAR_SHA256, exporter_sha256=digest(source))
    target = project / 'tests/data/end_gateway_native.json'
    target.write_bytes((json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n').encode())
    print({k:v for k,v in data.items() if k not in ('rings','cells')})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve())
