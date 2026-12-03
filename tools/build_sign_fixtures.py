"""Export Minecraft Java 26.1 sign editors, text tags and chunk block entity rows."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    source = project / 'tools/ExportSigns.java'
    run_probe(minecraft, java, reference, source)
    native = json.loads((reference / 'native-signs.json').read_bytes())
    rows = {name: bytes.fromhex(row['chunk_row_hex']) for name, row in native['samples'].items()}
    assert bytes.fromhex(native['chunk_list_hex']) == b'\x02' + rows['two_sided'] + rows['styled_hanging']
    assert native['line_limit_utf16'] == 384
    assert native['decoder_accepts'] == {'ascii_384': True, 'ascii_385': False, 'bmp_384': True,
                                        'bmp_385': False, 'emoji_192': True, 'emoji_193': False}
    sample = native['samples']['two_sided']
    ids = {}
    for name, framed, body in (
        ('open_sign_entity', native['open_front_packet_hex'], native['open_front_body_hex']),
        ('update_sign', native['update_front_packet_hex'], native['update_front_body_hex']),
        ('tile_entity_data', sample['block_entity_packet_hex'], sample['block_entity_body_hex']),
    ):
        raw, payload = bytes.fromhex(framed), bytes.fromhex(body)
        assert raw[0] < 128 and raw[1:] == payload
        ids[name] = raw[0]
    native.update(minecraft='26.1', protocol=775, ids=ids, jar_sha256=JAR_SHA256,
                  exporter_sha256=digest(source))
    target = project / 'tests/data/signs_native.json'
    target.write_text(json.dumps(native, separators=(',', ':')) + '\n', encoding='utf-8', newline='\n')
    print(f"Exported {len(rows)} native sign tags and chunk rows. Packet IDs {ids}.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
