"""Build TNT protocol and motion fixtures from the pinned 26.1 artifact."""
import argparse
import json
from pathlib import Path

from build_passive_spawning import JAR_SHA256, digest, run_probe


def build(minecraft, java, reference, project):
    exporter = project/'tools/ExportTnt.java'
    run_probe(minecraft,java,reference,exporter)
    native = reference/'native-tnt.json'
    model = json.loads(native.read_bytes())
    assert (model['fuse'],model['radius'])==(80,4.)
    assert len(model['wire'])==2 and all(len(trace)==16 for trace in model['traces'])
    tags = {'minecraft':'26.1','protocol':775,'jar_sha256':JAR_SHA256,
            'exporter_sha256':digest(exporter),'native_sha256':digest(native)}
    model.update(tags)
    for relative,value in (
        ('mcserver/data/tnt.json',{k:v for k,v in model.items() if k not in ('wire','traces','start','velocity')}),
        ('tests/data/tnt_native.json',model),
    ):
        (project/relative).write_bytes((json.dumps(value,separators=(',',':'),sort_keys=True)+'\n').encode())
    print('2 native TNT packets and 32 motion ticks')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for item in ('minecraft','java','reference'):
        parser.add_argument(item,type=Path)
    parser.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1])
    args=parser.parse_args()
    build(args.minecraft.resolve(),args.java.resolve(),args.reference.resolve(),args.project.resolve())
