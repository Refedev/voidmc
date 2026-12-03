"""Read signal geometry and timing from the pinned Minecraft 26.1 client."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project / 'tools/ExportRedstone.java'
    jar = run_probe(minecraft, java, reference, exporter)
    source = reference / 'native-redstone.json'
    native = json.loads(source.read_bytes())
    mask = (reference / 'native-redstone-conductors.bin').read_bytes()
    plate_support = (reference / 'native-redstone-plate-support.bin').read_bytes()

    def disassemble(cls):
        return subprocess.check_output([str(java.with_name('javap' + java.suffix)),
                                        '-p', '-c', '-cp', str(jar), cls], text=True)

    lamp = disassemble('net.minecraft.world.level.block.RedstoneLampBlock')
    assert re.search(r'iconst_4\s+\d+: invokevirtual .*Level.scheduleTick:', lamp)
    signal = disassemble('net.minecraft.world.level.SignalGetter')
    assert 'isRedstoneConductor:' in signal and 'getDirectSignalTo:' in signal
    assert 'hasNeighborSignal(' in signal and 'BlockPos.relative:' in signal
    plate = disassemble('net.minecraft.world.level.block.BasePressurePlateBlock')
    assert 'canSupportRigidBlock:' in plate and 'canSupportCenter:' in plate
    assert native['faces'] == ['down', 'up', 'north', 'south', 'west', 'east']
    assert (native['state_count'], len(mask)) == (29873, 3735)
    assert len(plate_support) == len(mask)
    assert len(native['controls']) == 31 and sum(len(row['states']) for row in native['controls']) == 420
    types = {row['type'] for row in native['controls']}
    assert types == {'LeverBlock', 'ButtonBlock', 'PressurePlateBlock', 'WeightedPressurePlateBlock'}
    assert {row['ticks'] for row in native['controls'] if row['type'] == 'ButtonBlock'} == {20, 30}
    assert {row['max_weight'] for row in native['controls'] if row['type'] == 'WeightedPressurePlateBlock'} == {15, 150}
    native.update(lamp_off_ticks=4, minecraft='26.1', protocol=775, jar_sha256=JAR_SHA256,
                  native_sha256=digest(source), conductor_sha256=hashlib.sha256(mask).hexdigest(),
                  plate_support_sha256=hashlib.sha256(plate_support).hexdigest(),
                  exporter_sha256=digest(exporter))
    (project / 'mcserver/data/redstone_conductors.bin').write_bytes(mask)
    (project / 'mcserver/data/redstone_plate_support.bin').write_bytes(plate_support)
    (project / 'mcserver/data/redstone.json').write_text(json.dumps(native, separators=(',', ':')) + '\n',
                                                        encoding='utf-8')
    print(f"Verified 420 control states, {len(native['receivers'])} receiver blocks and {sum(b.bit_count() for b in mask)} conductor states.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('minecraft', 'java', 'reference'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[1])
    options = parser.parse_args()
    build(options.minecraft.resolve(), options.java.resolve(), options.reference.resolve(), options.project.resolve())
