"""Development-only zombie attribute export from a pinned Minecraft26.1 client.

Executes registry/attribute bootstrap, never starts a world/server/client GUI.
The Python framework reads the small resulting table without Java.
"""
import argparse
from array import array
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

JAR_SHA256 = 'bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840'


def build(minecraft, jdk, reference, project):
    jar = minecraft / 'versions/26.1/26.1.jar'
    manifest_path = minecraft / 'versions/26.1/26.1.json'
    if hashlib.sha256(jar.read_bytes()).hexdigest() != JAR_SHA256:
        raise ValueError('Installed target is not the verified26.1 artifact')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    dependencies = []
    hashes = {}
    for library in manifest['libraries']:
        artifact = library.get('downloads', {}).get('artifact')
        if artifact is None:
            continue
        allowed = not library.get('rules')
        for rule in library.get('rules', []):
            operating_system = rule.get('os', {}).get('name')
            if operating_system is None or operating_system == ('windows' if os.name == 'nt' else 'linux'):
                allowed = rule['action'] == 'allow'
        if not allowed:
            continue
        path = minecraft / 'libraries' / artifact['path']
        if not path.exists():
            raise FileNotFoundError('Target dependency is not installed: ' + artifact['path'])
        digest = hashlib.sha1(path.read_bytes()).hexdigest()
        if digest != artifact['sha1']:
            raise ValueError('Target dependency identity mismatch: ' + artifact['path'])
        dependencies.append(path)
        hashes[artifact['path']] = digest
    reference.mkdir(parents=True, exist_ok=True)
    classes = reference / 'classes'
    classes.mkdir(exist_ok=True)
    java_source = project / 'tools/ExportMobData.java'
    classpath = os.pathsep.join(map(str, [jar, *dependencies]))
    for name, arguments in (
        ('compile', [str(jdk / 'javac.exe'), '-encoding', 'UTF-8', '-cp', classpath,
                     '-d', str(classes), str(java_source)]),
        ('export', [str(jdk / 'java.exe'), '-Xms64m', '-Xmx512m', '-Djava.awt.headless=true',
                    '-cp', os.pathsep.join([str(classes), classpath]),
                    'ExportMobData', str(reference)]),
    ):
        result = subprocess.run(arguments, cwd=reference, capture_output=True,
                                text=True, encoding='utf-8', timeout=180)
        (reference / (name + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
        if result.returncode:
            raise RuntimeError(name + ' failed:\n' + result.stdout[-2000:] + result.stderr[-4000:])
    native = json.loads((reference / 'native-mob.json').read_text(encoding='utf-8'))
    native['minecraft'] = '26.1'
    native['protocol'] = 775
    native['client_jar_sha256'] = JAR_SHA256
    native['exporter_sha256'] = hashlib.sha256(java_source.read_bytes()).hexdigest()
    (project / 'mcserver/data/zombie.json').write_text(json.dumps(native, indent=2) + '\n', encoding='utf-8')

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--minecraft',type=Path,required=True)
    parser.add_argument('--jdk-bin',type=Path,required=True)
    parser.add_argument('--reference',type=Path,required=True)
    args=parser.parse_args()
    build(args.minecraft,args.jdk_bin,args.reference,Path(__file__).resolve().parents[1])

