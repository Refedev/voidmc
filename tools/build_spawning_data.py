"""Pinned26.1 development export. Registry/predicates only, no world or GUI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile

JAR_SHA256='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'


def build(minecraft,jdk,reference,project):
    jar=minecraft/'versions/26.1/26.1.jar'
    if hashlib.sha256(jar.read_bytes()).hexdigest()!=JAR_SHA256:raise ValueError('Wrong26.1 artifact')
    manifest=json.loads((minecraft/'versions/26.1/26.1.json').read_text(encoding='utf-8'))
    libraries=[];identities={}
    for library in manifest['libraries']:
        artifact=library.get('downloads',{}).get('artifact')
        if artifact is None:continue
        allowed=not library.get('rules')
        for rule in library.get('rules',[]):
            operating_system=rule.get('os',{}).get('name')
            if operating_system is None or operating_system==('windows' if os.name=='nt' else 'linux'):allowed=rule['action']=='allow'
        if not allowed:continue
        path=minecraft/'libraries'/artifact['path'];digest=hashlib.sha1(path.read_bytes()).hexdigest()
        if digest!=artifact['sha1']:raise ValueError('Dependency changed: '+artifact['path'])
        libraries.append(path);identities[artifact['path']]=digest
    reference.mkdir(parents=True,exist_ok=True);classes=reference/'classes';classes.mkdir(exist_ok=True)
    source=project/'tools/ExportSpawningData.java'
    classpath=os.pathsep.join(map(str,[jar,*libraries]))
    for name,args in (
        ('compile',[str(jdk/'javac.exe'),'-encoding','UTF-8','-cp',classpath,'-d',str(classes),str(source)]),
        ('export',[str(jdk/'java.exe'),'-Xms64m','-Xmx512m','-Djava.awt.headless=true','-cp',os.pathsep.join((str(classes),classpath)),
                   'ExportSpawningData',str(reference)])):
        process=subprocess.run(args,cwd=reference,capture_output=True,text=True,encoding='utf-8',timeout=180)
        (reference/(name+'.log')).write_text(process.stdout+process.stderr,encoding='utf-8')
        if process.returncode:raise RuntimeError(name+' failed: '+process.stderr[-3000:])
    native=json.loads((reference/'native-spawning.json').read_text(encoding='utf-8'))
    if native['states']!=29873:raise ValueError('State ID contract changed')
    flags=bytearray((reference/'spawn_flags_raw.bin').read_bytes())
    with zipfile.ZipFile(jar) as archive:
        resources={}
        def resource(name):
            raw=archive.read(name);resources[name]=hashlib.sha256(raw).hexdigest();return json.loads(raw)
        def tag(name,seen=()):
            if name in seen:raise ValueError('Cyclic native tag')
            namespace,path=name.split(':',1);data=resource('data/'+namespace+'/tags/block/'+path+'.json');out=set()
            for value in data['values']:
                if isinstance(value,dict):value=value['id']
                if value.startswith('#'):out.update(tag(value[1:],seen+(name,)))
                else:out.add(value)
            return out
        # Bootstrap does not bind resource tags. Complete the two tag predicates
        # used by NaturalSpawner/NodeEvaluator from the same pinned native JAR.
        excluded=tag('minecraft:prevent_mob_spawning_inside')|tag('minecraft:fire')
        for name in excluded:
            lo,hi=native['blocks'][name]
            for state in range(lo,hi+1):flags[state]&=~2
        biomes={}
        for name in archive.namelist():
            if not name.startswith('data/minecraft/worldgen/biome/') or not name.endswith('.json'):continue
            rows=resource(name).get('spawners',{}).get('monster',[])
            zombie=next((r for r in rows if r['type']=='minecraft:zombie'),None)
            biomes['minecraft:'+name.rsplit('/',1)[1][:-5]]=(zombie['weight'] if zombie else 0,sum(r['weight'] for r in rows),
                zombie['minCount'] if zombie else 0,zombie['maxCount'] if zombie else 0)
        timeline=resource('data/minecraft/timeline/day.json')
        track=timeline['tracks']['minecraft:gameplay/sky_light_level']
        if track.get('ease','linear')!='linear' or track['modifier']!='multiply':raise ValueError('Unsupported sky-light track')
    (project/'mcserver/data/zombie_spawn.bin').write_bytes(flags)
    darken=(reference/'sky_darken.bin').read_bytes()
    if len(darken)!=timeline['period_ticks'] or max(darken)>15:raise ValueError('Native sky table malformed')
    (project/'mcserver/data/sky_darken.bin').write_bytes(darken)
    metadata={'minecraft':'26.1','protocol':775,'states':len(flags),'client_jar_sha256':JAR_SHA256,
        'exporter_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'flags_sha256':hashlib.sha256(flags).hexdigest(),
        'sky_period':timeline['period_ticks'],'sky_track':[(r['ticks'],r['value']) for r in track['keyframes']],
        'sky_darken_sha256':hashlib.sha256(darken).hexdigest(),'sky_fixtures':native['sky_fixtures'],
        'biomes':biomes,'tag_excluded':sorted(excluded),'resources_sha256':resources,
        'predicate_context':'EmptyBlockGetter/ZERO adult zombie, then exact native prevent-spawning/fire tags; no world oracle'}
    (project/'mcserver/data/spawning.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    (reference/'dependencies.json').write_text(json.dumps(identities,indent=2)+'\n',encoding='utf-8')
    print('Exported',len(flags),'state flags,',len(biomes),'biomes, native sky curve')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--minecraft',type=Path,required=True);parser.add_argument('--jdk-bin',type=Path,required=True)
    parser.add_argument('--reference',type=Path,required=True);args=parser.parse_args()
    build(args.minecraft,args.jdk_bin,args.reference,Path(__file__).resolve().parents[1])
