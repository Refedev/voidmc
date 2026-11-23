"""Verify the statistics ID spaces and wire fixtures against the pinned 26.1 client."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportStatistics.java'
    jar = run_probe(minecraft, java, reference, exporter)
    source = reference / 'native-statistics.json'
    native = json.loads(source.read_bytes())
    root = project / 'mcserver/data'
    blocks = json.loads((root / 'interactions.json').read_bytes())['blocks']
    assert native['blocks'] == ['minecraft:' + block[0] for block in blocks]
    state_blocks = reference / 'native-statistic-state-blocks.bin'
    assert state_blocks.read_bytes() == (root / 'state_blocks.bin').read_bytes()
    sys.path.insert(0, str(project))
    from mcserver.game_data import game_data
    items = game_data()
    assert native['items'] == [items.item_name(i) for i in range(len(items.item_stacks))]

    javap = java.with_name('javap' + java.suffix)
    game_protocols = subprocess.check_output(
        [str(javap), '-p', '-c', '-cp', str(jar), 'net.minecraft.network.protocol.game.GameProtocols'],
        text=True,
    )
    packets = {}
    for name in ('CLIENTBOUND_AWARD_STATS', 'SERVERBOUND_CLIENT_COMMAND'):
        direction = name.split('_', 1)[0]
        fields = re.findall(
            rf'// Field net/minecraft/network/protocol/\w+/\w+PacketTypes\.({direction}_\w+):'
            r'Lnet/minecraft/network/protocol/PacketType;', game_protocols,
        )
        packets[name] = fields.index(name)
    assert tuple(packets.values()) == (0x03, 0x0C)
    assert native['request'] == 1 and native['request_hex'] == '01' and native['empty_hex'] == '00'

    def names(key):
        return [name.removeprefix('minecraft:') for name in native[key]]

    types = names('types')
    assert types == ['mined', 'crafted', 'used', 'broken', 'picked_up', 'dropped', 'killed', 'killed_by', 'custom']
    limits = [len(native['blocks']), *[len(native['items'])] * 5, *[len(native['entities'])] * 2, len(native['custom'])]
    with ZipFile(jar) as archive:
        fish = json.loads(archive.read('data/minecraft/tags/item/fishes.json'))['values']
    fish_ids = [native['items'].index(name) for name in fish]
    runtime = dict(minecraft='26.1', protocol=775, jar_sha256=JAR_SHA256, exporter_sha256=digest(exporter),
                   native_sha256=digest(source), state_blocks_sha256=digest(state_blocks), packets=packets,
                   request=native['request'], types=types, limits=limits, custom=names('custom'),
                   entities=names('entities'), fish_ids=fish_ids)
    (root / 'statistics.json').write_text(json.dumps(runtime, indent=2) + '\n', encoding='utf-8')
    fixture = {key: native[key] for key in ('request_hex', 'empty_hex', 'sample_rows', 'sample_hex')}
    fixture.update(native_sha256=runtime['native_sha256'], value_limits=limits, packets=packets)
    (project / 'tests/data/statistics_native.json').write_text(
        json.dumps(fixture, separators=(',', ':')) + '\n', encoding='utf-8',
    )
    print(f'Verified {len(types)} native statistic categories, {sum(limits)} IDs and both play packet IDs.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for path in ('minecraft', 'java', 'reference'):
        parser.add_argument(path, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
