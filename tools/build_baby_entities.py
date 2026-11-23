from pathlib import Path
import argparse,hashlib,json,re

def build(reference,probe):
    root=Path(__file__).resolve().parents[1]
    hashes=json.loads((root/'mcserver/data/vitals.json').read_bytes())['sources']
    inputs={}
    for name in ('entities.json','protocol.json'):
        raw=(reference/name).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==hashes[name]
        inputs[name]=json.loads(raw)
    wire=inputs['protocol.json']['play']['toServer']['types']
    assert wire['packet'][1][0]['type'][1]['mappings']['0x1a']=='use_entity'
    assert wire['packet_use_entity'][1][2]=={'name':'location','type':'lpVec3'}
    names={v['name']:v for v in inputs['entities.json']}
    text=probe.read_text(encoding='utf-8')
    jar='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'
    assert 'jar '+jar in text and '[STDOUT]: failed ' not in text
    rows=[]
    no_offspring=set(re.findall(r'\[STDOUT\]: no_egg_offspring minecraft:(\w+)',text))
    for name,width,height,ageable,eye in re.findall(r'\[STDOUT\]: baby minecraft:(\w+) ([\d.]+) ([\d.]+) (true|false) ([\d.]+)',text):
        keys=names[name]['metadataKeys']
        key=next(i for i,k in enumerate(keys) if 'baby' in k)
        rows.append([name,float(width),float(height),key,ageable=='true',float(eye),name not in no_offspring])
    assert len(rows)==42
    candidates={name for name,v in names.items() if any('baby' in key for key in v['metadataKeys'])}
    adults=set(re.findall(r'\[STDOUT\]: adult_only minecraft:(\w+)',text))
    assert {row[0] for row in rows}==candidates-adults
    data=dict(version='26.1',protocol=775,jar_sha256=jar,age_ticks=24000,
              sources={n:hashes[n] for n in inputs},
              probe_sha256=hashlib.sha256((root/'tools/ExportBabyEntities.java').read_bytes()).hexdigest(),
              output_sha256=hashlib.sha256(probe.read_bytes()).hexdigest(),types=sorted(rows),
              scope='Controlled native Mob baby flags and default dimensions. Fixed ZombieVillager dimensions read directly. No world tick, breeding inheritance, attributes or finalizeSpawn simulation.')
    (root/'mcserver/data/baby_entities.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(rows),'native baby dimensions and metadata keys')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('reference',type=Path);p.add_argument('probe',type=Path)
    args=p.parse_args();build(args.reference,args.probe)
