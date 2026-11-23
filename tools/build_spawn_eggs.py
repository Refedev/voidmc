"""Compile ExportSpawnEggs stdout after checking it against the pinned 26.1 pick registry."""
import argparse
import json
from pathlib import Path
import re
import struct
import sys
import hashlib

def build(probe):
    data = Path(__file__).resolve().parents[1]/'mcserver/data'
    text=probe.read_text(encoding='utf-8')
    assert 'jar bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840' in text
    types = {name:identity for name,identity,_,_ in json.loads((data/'living_entities.json').read_bytes())['types']}
    picks = (data/'living_pick_items.bin').read_bytes()
    rows = []
    for item,name,health,peaceful in re.findall(r'^(?:.*?\[STDOUT\]: )?egg (\d+) minecraft:(\w+) ([\d.]+) (true|false)$',probe.read_text(encoding='utf-8'),re.M):
        identity = types[name]
        assert int(item)==struct.unpack_from('>H',picks,2*identity)[0]
        rows.append((int(item),identity,float(health),peaceful=='true'))
    assert len(rows)==len({r[0] for r in rows})==87
    (data/'spawn_eggs.bin').write_bytes(b''.join(struct.pack('>HHf?',*r) for r in sorted(rows)))
    print('Compiled',len(rows),'egg records')
    sys.path.insert(0,str(data.parents[1]))
    from mcserver.interaction_data import interaction_data
    collision = interaction_data()
    states=[0]*len(collision.state_shapes)
    offsets=[]
    payloads=bytearray()
    cached={}
    shape_rows=re.findall(r'\[STDOUT\]: outline (\d+) ([\d.:]+) (\[.*\])',probe.read_text(encoding='utf-8'))
    assert len(shape_rows)==29873
    digest=hashlib.sha256()
    for identity,offset_spec,boxes in shape_rows:
        state=int(identity)
        flag,horizontal,vertical=map(float,offset_spec.split(':'))
        boxes=json.loads(boxes)
        digest.update((json.dumps([state,sorted([[round(v,6) for v in box] for box in boxes])],separators=(',',':'))+'\n').encode())
        packed=sorted(struct.pack('>6f',*box) for box in boxes)
        if not flag and packed==sorted(struct.pack('>6f',*box) for box in collision.boxes(state)):continue
        payload=struct.pack('>BffH',int(flag),horizontal,vertical,len(boxes))+b''.join(packed)
        if payload not in cached:
            offsets.append(len(payloads))
            cached[payload]=len(offsets)
            payloads.extend(payload)
        states[state]=cached[payload]
    result=bytearray(struct.pack('>HH',len(states),len(offsets)))
    result.extend(struct.pack('>'+str(len(states))+'H',*states))
    result.extend(struct.pack('>'+str(len(offsets))+'I',*offsets))
    result.extend(payloads)
    (data/'outline_overrides.bin').write_bytes(result)
    print(len(offsets),'outline shapes;',len(result),'bytes')
    report=dict(version='26.1',jar_sha256='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840',
                stdout_sha256=hashlib.sha256(probe.read_bytes()).hexdigest(),
                probe_sha256=hashlib.sha256((data.parents[1]/'tools/ExportSpawnEggs.java').read_bytes()).hexdigest(),
                shapes=len(shape_rows),eggs=len(rows),outline_shapes=len(offsets),
                scope='Registry attributes and static outline boxes, empty neighbouring blocks and block entities. Offsets normalized to local shape.')
    (data/'spawn_eggs.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    samples=[]
    for state,x,y,z,dx,dy,dz in re.findall(r'\[STDOUT\]: offset (\d+) (-?\d+) (-?\d+) (-?\d+) (\S+) (\S+) (\S+)',text):
        samples.append([int(state),[int(x),int(y),int(z)],[float(dx),float(dy),float(dz)]])
    assert len(samples)==262
    fixture=dict(outline_normalized_sha256=digest.hexdigest(),offsets=samples,
                 jar_sha256=report['jar_sha256'],scope=report['scope'])
    (data.parents[1]/'tests/data/spawn_eggs_native.json').write_text(json.dumps(fixture,separators=(',',':'))+'\n',encoding='utf-8')

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('probe',type=Path)
    build(parser.parse_args().probe)
