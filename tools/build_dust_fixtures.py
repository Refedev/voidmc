"""Generate 26.1 dust geometry, analog power traces and compact block traits."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportRedstoneDust.java'
    run_probe(minecraft, java, reference, exporter)
    result = json.loads((reference / 'native-dust.json').read_bytes())
    raw = (reference / 'native-dust-traits.bin').read_bytes()
    traits = struct.unpack('<29873H', raw)
    palette = sorted(set(traits))
    indices = {value: index for index, value in enumerate(palette)}
    packed = bytes(indices[value] for value in traits)
    pages = [packed[start:start+32].ljust(32, b'\0') for start in range(0, len(packed), 32)]
    unique_pages = list(dict.fromkeys(pages))
    page_ids = {page: index for index, page in enumerate(unique_pages)}
    directory = [page_ids[page] for page in pages]
    codes = bytes(result.pop('codes'))
    lo, hi = result['range']
    assert hi - lo + 1 == len(codes) == 1296
    assert len(result['samples']) == 112 and len(result['circuits']) == 3
    item = result['item']
    dot, cross = result['basis']
    header = struct.pack('<5H', item, dot, cross, len(palette), len(unique_pages))
    binary = b''.join((header, struct.pack(f'<{len(palette)}H', *palette),
                       struct.pack(f'<{len(directory)}H', *directory), *unique_pages, codes))
    data = project / 'mcserver/data'
    (data / 'redstone_dust.bin').write_bytes(binary)
    # The regular gameplay table builder also emits this native block-item alias.
    for name, updates in (('item_states', [(item, dot)]),
                          ('state_items', [(state, item) for state in range(lo, hi + 1)])):
        target = data / (name + '.bin')
        table = bytearray(target.read_bytes())
        for index, value in updates:
            assert struct.unpack_from('<H', table, index*2)[0] in (65535, value)
            struct.pack_into('<H', table, index*2, value)
        target.write_bytes(table)
    result.update(minecraft='26.1', protocol=775, jar_sha256=JAR_SHA256, exporter_sha256=digest(exporter),
                  traits_sha256=hashlib.sha256(raw).hexdigest(), codes_sha256=hashlib.sha256(codes).hexdigest(),
                  binary_sha256=hashlib.sha256(binary).hexdigest())
    (project / 'tests/data/redstone_dust_native.json').write_text(
        json.dumps(result, separators=(',', ':')) + '\n', encoding='utf-8', newline='\n')
    print(f'{len(traits)} states, {len(palette)} traits, {len(unique_pages)} pages, {len(binary)} bytes.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
