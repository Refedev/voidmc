"""Build compact bed and respawn anchor rules and packet fixtures from an installed Java 26.1 JAR."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe
from build_shore_fixtures import expand_tag


def build(minecraft, java, reference, project):
    jar = minecraft / 'versions/26.1/26.1.jar'
    if digest(jar) != JAR_SHA256:
        raise ValueError('Requires the pinned Minecraft Java 26.1 artifact')
    reference.mkdir(parents=True, exist_ok=True)
    hashes = {}
    with ZipFile(jar) as archive:
        def read(name):
            payload = archive.read('data/minecraft/' + name + '.json')
            hashes[name] = hashlib.sha256(payload).hexdigest()
            return json.loads(payload)

        flags = ('fire', 'climbable', 'invalid_spawn_inside')
        rows = [f'{name} {block}' for name in flags for block in expand_tag(archive, 'block', 'minecraft:'+name)]
        (reference/'bed-tags.txt').write_text('\n'.join(rows)+'\n', encoding='utf-8')
        timeline = read('timeline/day')
        period = timeline['period_ticks']
        wake_mark = timeline['time_markers']['minecraft:wake_up_from_sleep']
        dimensions = {name: read('dimension_type/'+name) for name in
                      ('overworld','overworld_caves','the_nether','the_end')}
        rules = {'minecraft:'+name: dim['attributes']['minecraft:gameplay/bed_rule'] for name,dim in dimensions.items()}
        anchor_worlds = ['minecraft:'+name for name,dim in dimensions.items()
                         if dim['attributes']['minecraft:gameplay/respawn_anchor_works']]
        assert anchor_worlds == ['minecraft:the_nether']
        assert {v['can_sleep'] for v in rules.values()} == {'when_dark','never'}

    exporter = project/'tools/ExportSleep.java'
    # Java argument files may decode non-ASCII project paths incorrectly on Windows.
    (reference/exporter.name).write_bytes(exporter.read_bytes())
    run_probe(minecraft,java,reference,Path(exporter.name))
    path = reference/'native-sleep.json'
    native = json.loads(path.read_bytes())
    assert (len(native['stand_cases']),len(native['offsets']),len(native['quorum'])) == (64,8,36)
    assert len(native['anchor_offsets']) == 25 and len(native['anchor_cases']) == 30
    blob = (reference/'bed-flags.bin').read_bytes()
    assert len(blob) == 14937

    javap = java.with_name('javap'+java.suffix)
    protocol = subprocess.check_output([str(javap), '-p', '-c', '-cp', str(jar), 'net.minecraft.network.protocol.game.GameProtocols'], text=True)
    names = re.findall(r'// Field net/minecraft/network/protocol/\w+/\w+PacketTypes\.((?:CLIENTBOUND|SERVERBOUND)_\w+):Lnet/minecraft/network/protocol/PacketType;',protocol)
    by_direction = {direction:[name for name in names if name.startswith(direction+'_')] for direction in ('CLIENTBOUND','SERVERBOUND')}
    packet_ids = {name: by_direction[name.split('_',1)[0]].index(name) for name in (
        'CLIENTBOUND_ANIMATE','CLIENTBOUND_GAME_EVENT','CLIENTBOUND_SET_ACTION_BAR_TEXT',
        'CLIENTBOUND_SET_ENTITY_DATA','SERVERBOUND_PLAYER_COMMAND')}
    assert list(packet_ids.values()) == [0x02,0x26,0x57,0x63,0x2a], packet_ids

    # The existing table is independently sampled from 26.1's sky-light track.
    # Level.isDarkOutside for a non-fixed clock is skyDarken >= 4.
    sky = (project/'mcserver/data/sky_darken.bin').read_bytes()
    assert len(sky) == period
    dark = [index for index, amount in enumerate(sky) if amount >= 4]
    assert len(dark) == dark[-1]-dark[0]+1
    runtime = {key:native[key] for key in ('pose','location','wake','action','duration','dimensions','offsets','monsters')}
    runtime.update(minecraft='26.1',protocol=775,jar_sha256=digest(jar),exporter_sha256=digest(exporter),
                   native_sha256=digest(path),flags_sha256=hashlib.sha256(blob).hexdigest(),
                   sky_sha256=hashlib.sha256(sky).hexdigest(),sources=hashes,packet_ids=packet_ids,
                   period=period,dawn=wake_mark,dark=[dark[0],dark[-1]+1],rules=rules,
                   anchor_worlds=anchor_worlds,anchor_offsets=native['anchor_offsets'],
                   missing_reason=int(native['missing_hex'][:2],16))
    (project/'mcserver/data/sleep_flags.bin').write_bytes(blob)
    (project/'mcserver/data/sleep.json').write_text(json.dumps(runtime,indent=2)+'\n',encoding='utf-8')
    fixture = {key:native[key] for key in ('sleeping','standing','wake_hex','missing_hex','bar_hex','stand_cases','quorum','anchor_cases')}
    fixture['native_sha256'] = runtime['native_sha256']
    (project/'tests/data/sleep_native.json').write_text(json.dumps(fixture,separators=(',',':'))+'\n',encoding='utf-8')
    print(f"Verified 26.1 bed wire fields, 64 bed, 30 anchor and 36 quorum cases. Dark range {runtime['dark']}.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft',type=Path)
    parser.add_argument('java',type=Path)
    parser.add_argument('reference',type=Path)
    parser.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(),args.java.resolve(),args.reference.resolve(),args.project.resolve())
