"""Regenerate locator bar frames using the pinned installed 26.1 client."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference):
    project = Path(__file__).resolve().parents[1]
    source = project / 'tools/ExportWaypoints.java'
    # Keep non-ASCII workspace paths out of Windows Java argument files.
    reference.mkdir(parents=True, exist_ok=True)
    (reference / source.name).write_bytes(source.read_bytes())
    run_probe(minecraft, java, reference, Path(source.name))
    frames = json.loads((reference / 'native-waypoints.json').read_bytes())
    masks = json.loads((reference / 'native-masks.json').read_bytes())
    fixture = dict(frames=frames, masks=masks, jar_sha256=JAR_SHA256, exporter_sha256=digest(source))
    target = project / 'tests/data/waypoints_native.json'
    target.write_bytes((json.dumps(fixture, indent=2, sort_keys=True) + '\n').encode())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve())
