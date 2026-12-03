"""Generate the compact sign support table and its native reference fixtures."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project / 'tools/ExportSignPlacement.java'
    run_probe(minecraft, java, reference, source)
    raw = (reference / 'native-sign-support.bin').read_bytes()
    native = json.loads((reference / 'native-sign-placement.json').read_bytes())
    assert len(raw) == 29873 and len(native['variants']) == 48
    pages = [raw[start:start + 32].ljust(32, b'\0') for start in range(0, len(raw), 32)]
    unique = {page: index for index, page in enumerate(dict.fromkeys(pages))}
    table = struct.pack(f'<{len(pages)}H', *(unique[page] for page in pages)) + b''.join(unique)
    data_dir = project / 'mcserver/data'
    (data_dir / 'sign_support.bin').write_bytes(table)
    runtime = {field: native[field] for field in ('applicators', 'sounds', 'types', 'wax_event')}
    (data_dir / 'signs.json').write_bytes((json.dumps(runtime, separators=(',', ':')) + '\n').encode())
    reverse_file = data_dir / 'state_items.bin'
    reverse = bytearray(reverse_file.read_bytes())
    for name, first, last, item in native['variants']:
        for state in range(first, last + 1):
            previous, = struct.unpack_from('<H', reverse, state * 2)
            if '_wall_' in name:
                assert previous in (65535, item)
                struct.pack_into('<H', reverse, state * 2, item)
            else:
                assert previous == item
    reverse_file.write_bytes(reverse)
    native.update(jar_sha256=JAR_SHA256, exporter_sha256=digest(source),
                  support_sha256=hashlib.sha256(raw).hexdigest(),
                  table_sha256=hashlib.sha256(table).hexdigest())
    (project / 'tests/data/sign_placement_native.json').write_bytes(
        (json.dumps(native, separators=(',', ':')) + '\n').encode())
    print(f"{len(raw)} states, {len(unique)} pages, {len(table)} bytes, {len(native['support'])} placement samples")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
