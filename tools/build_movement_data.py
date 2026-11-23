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
    source=project/'tools/ExportMovementData.java';classpath=os.pathsep.join(map(str,[jar,*libraries]))
    for name,args in (
        ('compile',[str(jdk/'javac.exe'),'-encoding','UTF-8','-cp',classpath,'-d',str(classes),str(source)]),
        ('export',[str(jdk/'java.exe'),'-Xms64m','-Xmx512m','-Djava.awt.headless=true','-cp',os.pathsep.join((str(classes),classpath)),
                   'ExportMovementData',str(reference/'native-movement.json')])):
        process=subprocess.run(args,cwd=reference,capture_output=True,text=True,encoding='utf-8',timeout=180)
        (reference/(name+'.log')).write_text(process.stdout+process.stderr,encoding='utf-8')
        if process.returncode:raise RuntimeError(name+' failed: '+process.stderr[-3000:])
    data=json.loads((reference/'native-movement.json').read_text(encoding='utf-8'))
    data.update(minecraft='26.1',protocol=775,client_jar_sha256=JAR_SHA256,
        exporter_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        evidence='Native Avatar pose table and attribute defaults; no world/movement execution')
    (project/'mcserver/data/movement.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    (reference/'dependencies.json').write_text(json.dumps(identities,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(data))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--minecraft',type=Path,required=True);parser.add_argument('--jdk-bin',type=Path,required=True)
    parser.add_argument('--reference',type=Path,required=True);args=parser.parse_args()
    build(args.minecraft,args.jdk_bin,args.reference,Path(__file__).resolve().parents[1])
