"""Export pinned native movement constants using an installed JDK; no downloads."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

JAR_SHA256='bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'


def build(minecraft,jdk,reference,project):
    minecraft,jdk,reference,project=(p.resolve() for p in (minecraft,jdk,reference,project))
    jar=minecraft/'versions/26.1/26.1.jar'
    if hashlib.sha256(jar.read_bytes()).hexdigest()!=JAR_SHA256:raise ValueError('Wrong 26.1 artifact')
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
    source=project/'tools/ExportLandingData.java';classpath=os.pathsep.join(map(str,[jar,*libraries]))
    for name,args in (
        ('compile',[str(jdk/'javac.exe'),'-encoding','UTF-8','-cp',classpath,'-d',str(classes),str(source)]),
        ('export',[str(jdk/'java.exe'),'-Xms64m','-Xmx512m','-Djava.awt.headless=true','-cp',os.pathsep.join((str(classes),classpath)),
                   'ExportLandingData',str(reference/'native-landing.json')])):
        process=subprocess.run(args,cwd=reference,capture_output=True,text=True,encoding='utf-8',timeout=180)
        (reference/(name+'.log')).write_text(process.stdout+process.stderr,encoding='utf-8')
        if process.returncode:raise RuntimeError(name+' failed: '+process.stderr[-3000:])
    data=json.loads((reference/'native-landing.json').read_text(encoding='utf-8'))
    import zipfile
    import sys
    sys.path.insert(0,str(project))
    from mcserver import Server
    server=Server();resources={}
    with zipfile.ZipFile(jar) as archive:
        def resource(name):
            raw=archive.read(name);resources[name]=hashlib.sha256(raw).hexdigest();return json.loads(raw)
        def tag(name,seen=()):
            if name in seen:raise ValueError('cyclic tag')
            namespace,path=name.split(':',1);out=set()
            for value in resource('data/'+namespace+'/tags/damage_type/'+path+'.json')['values']:
                if isinstance(value,dict):value=value['id']
                if value.startswith('#'):out.update(tag(value[1:],seen+(name,)))
                else:out.add(value)
            return out
        names=[n.rsplit('/',1)[-1][:-5] for n in archive.namelist() if n.startswith('data/minecraft/enchantment/') and n.endswith('.json')]
        ordered=sorted((server.registries.index_of('minecraft:enchantment','minecraft:'+n),'minecraft:'+n) for n in names)
        if [n for n,_ in ordered]!=list(range(len(names))):raise ValueError('sent enchantment registry mismatch')
        data['enchantment_registry']=[name for _,name in ordered]
        data['enchantments']={name:resource('data/minecraft/enchantment/'+name+'.json') for name in ('protection','feather_falling')}
        data['damage_tags']={name:sorted(tag('minecraft:'+name)) for name in ('is_fall','bypasses_enchantments','bypasses_invulnerability')}
    data.update(minecraft='26.1',protocol=775,client_jar_sha256=JAR_SHA256,
        exporter_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),resources_sha256=resources,
        evidence='Native registry/codec/CombatRules probes plus pinned static fallOn analysis; no world/GUI oracle',
        landing_policies={'hay_block':{'multiplier':0.20000000298023224},'honey_block':{'multiplier':0.20000000298023224},
            'slime_block':{'multiplier':0.0},'bed':{'distance_scale':0.5},
            'pointed_dripstone_tip_up':{'distance_add':2.5,'multiplier':2.0,'damage_type':'minecraft:stalagmite'}})
    (project/'mcserver/data/landing.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    (reference/'dependencies.json').write_text(json.dumps(identities,indent=2)+'\n',encoding='utf-8')
    print('Exported native landing attributes, jump boost, enchantment codec/math fixtures and',len(names),'sent enchantments')



if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--minecraft',type=Path,required=True);parser.add_argument('--jdk-bin',type=Path,required=True)
    parser.add_argument('--reference',type=Path,required=True);args=parser.parse_args()
    build(args.minecraft,args.jdk_bin,args.reference,Path(__file__).resolve().parents[1])
