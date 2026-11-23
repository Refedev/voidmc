"""Verify and export compact 26.1 air rules from the pinned local client."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportBreathing.java'
    jar = run_probe(minecraft, java, reference, exporter)
    native_path = reference / 'native-breathing.json'
    native = json.loads(native_path.read_bytes())
    data_dir = project / 'mcserver/data'
    fluids_path = reference / 'native-fluids.bin'
    fluids = fluids_path.read_bytes()
    assert len(fluids) == 29873 and fluids == (data_dir / 'fire_fluids.bin').read_bytes()
    assert len(native['bubbles']) == 2 and all(fluids[state] == 8 for state in native['bubbles'])

    hashes = {}
    with ZipFile(jar) as archive:
        def read(name):
            payload = archive.read(f'data/minecraft/{name}.json')
            hashes[name] = hashlib.sha256(payload).hexdigest()
            return json.loads(payload)

        assert read('tags/fluid/water')['values'] == ['minecraft:water', 'minecraft:flowing_water']
        damage = read('damage_type/drown')
        assert damage['effects'] == 'drowning' and damage['message_id'] == 'drown'
        respiration = read('enchantment/respiration')
    assert respiration['slots'] == ['head'] and respiration['max_level'] == 3
    (bonus,) = respiration['effects']['minecraft:attributes']
    assert bonus['attribute'] == 'minecraft:oxygen_bonus' and bonus['operation'] == 'add_value'
    assert bonus['amount'] == {'type': 'minecraft:linear', 'base': 1., 'per_level_above_first': 1.}

    javap = java.with_name('javap' + java.suffix)
    living = subprocess.check_output([str(javap), '-p', '-c', '-cp', str(jar),
                                      'net.minecraft.world.entity.LivingEntity'], text=True)
    assert re.search(r'Method .*DamageSources\.drown:.*\n\s*\d+: fconst_2\s*\n\s*\d+: invokevirtual .*hurtServer', living)
    protocol = subprocess.check_output([str(javap), '-p', '-c', '-cp', str(jar),
                                        'net.minecraft.network.protocol.game.GameProtocols'], text=True)
    names = re.findall(r'// Field net/minecraft/network/protocol/\w+/\w+PacketTypes\.(CLIENTBOUND_\w+):Lnet/minecraft/network/protocol/PacketType;', protocol)
    packets = {name: names.index(name) for name in ('CLIENTBOUND_ENTITY_EVENT', 'CLIENTBOUND_SET_ENTITY_DATA')}
    assert list(packets.values()) == [0x22, 0x63], packets

    effects = json.loads((data_dir / 'effects.json').read_bytes())['ids']
    assert native['effects'] == [effects[name] for name in ('water_breathing', 'conduit_power', 'breath_of_the_nautilus')]
    potions = json.loads((data_dir / 'potions.json').read_bytes())['names']
    assert list(map(int, native['potions'])) == [potions.index('minecraft:' + name)
                                                for name in ('water_breathing', 'long_water_breathing')]
    assert len(native['recovery_cases']) == 11 and len(native['drain_cases']) == 40
    assert len(native['surface_cases']) == 48 and len(native['protection_cases']) == 8
    recovery = {before: after for before, after, _ in native['recovery_cases']}
    threshold = max(before for before, _, hurts in native['recovery_cases'] if hurts)
    eye = dict(zip(('standing', 'crouching', 'swimming', 'sleeping'), native['eye_heights']))
    runtime = {key: native[key] for key in ('metadata', 'effects', 'bubbles', 'drown_status', 'potions')}
    runtime.update(minecraft='26.1', protocol=775, air=[native['full_air'], recovery[0], threshold, 2.],
                   eye_heights=eye, damage_type='minecraft:drown', jar_sha256=JAR_SHA256, exporter_sha256=digest(exporter),
                   native_sha256=digest(native_path), fluid_sha256=digest(fluids_path), sources=hashes, packets=packets)
    (data_dir / 'breathing.json').write_text(json.dumps(runtime, indent=2)+'\n', encoding='utf-8')
    native['native_sha256'] = runtime['native_sha256']
    (project / 'tests/data/breathing_native.json').write_text(json.dumps(native, separators=(',', ':'))+'\n', encoding='utf-8')
    print('Verified 29,873 shared fluid states, 107 native air/effect/surface cases and two base potions.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft', type=Path)
    parser.add_argument('java', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.java.resolve(), args.reference.resolve(), args.project.resolve())
