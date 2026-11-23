"""Pinned sweep defaults, payload-free particle schemas and native probe fixtures."""
from pathlib import Path
from zipfile import ZipFile
import argparse,hashlib,json,struct
def build(jar,reference,probe):
    root=Path(__file__).resolve().parents[1];out=root/'mcserver/data'
    digest=hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest==json.loads((out/'melee.json').read_text())['jar_sha256']
    hashes=json.loads((out/'vitals.json').read_text())['sources'];inputs={}
    for name in ('protocol.json','items.json'):
        raw=(reference/name).read_bytes();assert hashlib.sha256(raw).hexdigest()==hashes[name];inputs[name]=json.loads(raw)
    particle=inputs['protocol.json']['types']['Particle'][1];names=particle[0]['type'][1]['mappings'];payload=particle[1]['type'][1]['fields']
    flags=bytes(int(payload.get(names[str(i)],'void')=='void') for i in range(len(names)))
    assert names['67']=='sweep_attack' and flags[67] and not flags[1]
    with ZipFile(jar) as z:
        tag=z.read('data/minecraft/tags/item/swords.json');ench=z.read('data/minecraft/enchantment/sweeping_edge.json')
        values=json.loads(tag)['values'];assert all(not v.startswith('#') for v in values)
        ids={v['name']:v['id'] for v in inputs['items.json']};swords=sorted(ids[v.split(':')[-1]] for v in values)
        raw=json.loads(ench);effect,=raw['effects']['minecraft:attributes'];assert effect['attribute']=='minecraft:sweeping_damage_ratio'
        assert b'entity.player.attack.sweep' in z.read('net/minecraft/sounds/SoundEvents.class')
    cases=[];native_particle=native_speed=None
    for line in probe.read_text(encoding='utf-8').splitlines():
        if '[STDOUT]: ' not in line:continue
        row=line.split('[STDOUT]: ',1)[1].split()
        if row[0]=='sweep':cases.append([int(row[1]),float(row[2]),row[3]=='true'])
        elif row[0]=='particle':native_particle=int(row[1])
        elif row[0]=='movement':native_speed=float(row[1])
    assert len(cases)==80 and native_particle==67 and native_speed==.10000000149011612
    data=dict(version='26.1',protocol=775,jar_sha256=digest,swords=swords,particle=native_particle,movement_speed=native_speed,
              swept_box=[1.,.25,1.],distance_squared=9.,extra_knockback=.4000000059604645,
              sweeping_edge=raw['max_level'],ratio=effect['amount'],sources={
                  'swords_tag':hashlib.sha256(tag).hexdigest(),'sweeping_edge':hashlib.sha256(ench).hexdigest(),
                  'protocol.json':hashes['protocol.json'],'items.json':hashes['items.json']})
    (out/'sweep.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8');(out/'simple_particles.bin').write_bytes(flags)
    source=(probe.parent/'SweepMathProbe.java').read_bytes();(root/'tools/SweepMathProbe.java').write_bytes(source)
    fixture=dict(jar_sha256=digest,probe_sha256=hashlib.sha256(source).hexdigest(),sweep=cases,particle=native_particle,movement_speed=native_speed,
                 scope='Native private Player.isSweepAttack with controlled ground/movement/sword membership; native particle registry ID and player base attribute. No running world.',
                 wire_particle=(bytes((0,0))+struct.pack('>dddffffi',1.,2.,3.,0.,0.,1.,0.,0)+bytes((67,))).hex())
    (root/'tests/data/sweep_native.json').write_text(json.dumps(fixture,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(swords),'native swords,',len(flags),'particle schemas and',len(cases),'native sweep cases')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('jar',type=Path);p.add_argument('reference',type=Path);p.add_argument('probe',type=Path)
    a=p.parse_args();build(a.jar,a.reference,a.probe)
