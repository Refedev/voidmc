"""Build named 26.1 lightning tables and native packet/lifecycle fixtures."""
import argparse
import hashlib
import json
from pathlib import Path
from struct import pack
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def write_json(path, value):
    path.write_bytes((json.dumps(value, separators=(',', ':'), sort_keys=True) + '\n').encode())


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportLightning.java'
    jar = run_probe(minecraft, java, reference, exporter)
    native = reference / 'native-lightning.json'
    rows = json.loads(native.read_bytes())
    provenance = {'minecraft': '26.1', 'protocol': 775, 'jar_sha256': JAR_SHA256,
                  'exporter_sha256': digest(exporter), 'native_sha256': digest(native)}
    assert rows['update_interval'] == 2147483647
    assert bytes.fromhex(rows['spawn'])[0] == 1
    assert len(rows['lifecycle']) == 13 and len(rows['precipitation']) == 290
    rod_rows = {}
    for state, off, on, powered, weak, direct, (ticks, (effect, axis)) in rows['rods']:
        assert state == (on if powered else off) and ticks == 8 and effect == 3002
        assert set(weak) == ({15} if powered else {0})
        assert sum(direct) == (15 if powered else 0)
        rod_rows[state] = [off, on, axis, direct.index(15) if powered else -1]
    biomes = {}
    with ZipFile(jar) as archive:
        for path in archive.namelist():
            if path.startswith('data/minecraft/worldgen/biome/') and path.endswith('.json'):
                biome = json.loads(archive.read(path))
                name = 'minecraft:' + path.rsplit('/', 1)[1][:-5]
                biomes[name] = [biome['temperature'], biome.get('temperature_modifier') == 'frozen',
                                biome['has_precipitation']]
    fire = (reference / 'native-fire-ignition.bin').read_bytes()
    assert len(fire) == 29873 and set(fire) <= {0, 1, 2, 3} and sum(bool(row & 2) for row in fire) == 2
    flags = bytearray((len(fire) + 3) // 4)
    for index, value in enumerate(fire):
        flags[index >> 2] |= value << (2 * (index & 3))
    data = project / 'mcserver/data'
    write_json(data / 'lightning_rods.json', provenance | {
        'range': rows['rod_range'], 'ticks': 8, 'effect': 3002, 'states': rod_rows,
    })
    (data / 'lightning_fire.bin').write_bytes(flags)
    copper = sorted(rows['copper'])
    # Sorted sparse columns of state, clean state and previous oxidation state.
    packed_copper = b''.join(pack('<H', value & 65535) for column in zip(*copper) for value in column)
    (data / 'lightning_copper.bin').write_bytes(packed_copper)
    write_json(data / 'lightning.json', provenance | {
        'entity': rows['entity'], 'tracking_chunks': rows['tracking_chunks'],
        'copper_sha256': hashlib.sha256(packed_copper).hexdigest(),
        'fire_sha256': hashlib.sha256(flags).hexdigest(),
    })
    write_json(data / 'weather_climate.json', provenance | {'noise': rows['noise'], 'biomes': biomes})
    write_json(project / 'tests/data/lightning_native.json', provenance | {
        name: rows[name] for name in ('spawn', 'remove', 'lifecycle', 'precipitation')
    })
    print(len(rod_rows), 'rod states;', len(rows['copper']), 'copper states;',
          len(biomes), 'biomes;', sum(len(row[3]) for row in rows['lifecycle']), 'bolt ticks')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
