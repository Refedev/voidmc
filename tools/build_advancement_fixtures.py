"""Export and check advancement packets with the pinned Minecraft 26.1 client."""
import argparse
import json
from pathlib import Path
import re
import subprocess

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportAdvancements.java'
    jar = run_probe(minecraft, java, reference, exporter)
    source = reference / 'native-advancements.json'
    native = json.loads(source.read_bytes())
    code = subprocess.check_output(
        [str(java.with_name('javap' + java.suffix)), '-p', '-c', '-cp', str(jar),
         'net.minecraft.network.protocol.game.GameProtocols'],
        text=True,
    )
    fields = re.findall(r'// Field net/minecraft/network/protocol/\w+/\w+PacketTypes\.'
                        r'((?:CLIENTBOUND|SERVERBOUND)_\w+):Lnet/minecraft/network/protocol/PacketType;', code)
    packets = {}
    for name in ('CLIENTBOUND_UPDATE_ADVANCEMENTS', 'CLIENTBOUND_SELECT_ADVANCEMENTS_TAB',
                 'SERVERBOUND_SEEN_ADVANCEMENTS'):
        direction = name.split('_', 1)[0]
        packets[name] = [entry for entry in fields if entry.startswith(direction)].index(name)
    assert tuple(packets.values()) == (0x82, 0x55, 0x32)
    assert (native['reset'], native['closed'], native['clear_tab']) == ('0100000000', '01', '00')
    native.update(minecraft='26.1', protocol=775, jar_sha256=JAR_SHA256, native_sha256=digest(source),
                  exporter_sha256=digest(exporter), packets=packets)
    (project / 'tests/data/advancements_native.json').write_text(
        json.dumps(native, separators=(',', ':')) + '\n', encoding='utf-8',
    )
    print('Verified three 26.1 advancement packet IDs and eight native packet bodies.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    options = parser.parse_args()
    build(options.minecraft.resolve(), options.java.resolve(), options.reference.resolve(), options.project.resolve())
