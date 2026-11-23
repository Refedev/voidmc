"""Development-only export from an installed, pinned Minecraft26.1 client.

Executes block metadata bootstrap, never starts a world/server/client GUI.
The Python framework reads the resulting compact files without Java.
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
    java_source = project / 'tools/ExportLightData.java'
    classpath = os.pathsep.join(map(str, [jar, *dependencies]))
    for name, arguments in (
        ('compile', [str(jdk / 'javac.exe'), '-encoding', 'UTF-8', '-cp', classpath,
                     '-d', str(classes), str(java_source)]),
        ('export', [str(jdk / 'java.exe'), '-Xms64m', '-Xmx512m', '-Djava.awt.headless=true',
                    '-cp', os.pathsep.join([str(classes), classpath]),
                    'ExportLightData', str(reference)]),
    ):
        result = subprocess.run(arguments, cwd=reference, capture_output=True,
                                text=True, encoding='utf-8', timeout=180)
        (reference / (name + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
        if result.returncode:
            raise RuntimeError(name + ' failed:\n' + result.stdout[-2000:] + result.stderr[-4000:])
    native = json.loads((reference / 'native-light.json').read_text(encoding='utf-8'))
    if native['states'] != 29873 or native['directions'] != ['DOWN', 'UP', 'NORTH', 'SOUTH', 'WEST', 'EAST']:
        raise ValueError('Native state IDs/direction contract differs from target protocol')
    faces = array('H')
    faces.frombytes((reference / 'state_faces_be.bin').read_bytes())
    if sys.byteorder == 'little':
        faces.byteswap()
    patterns, ids, lookup = [], [], {}
    for first in range(0, len(faces), 6):
        pattern = tuple(faces[first:first + 6])
        if pattern not in lookup:
            lookup[pattern] = len(lookup)
            patterns.extend(pattern)
        ids.append(lookup[pattern])
    output = project / 'mcserver/data'
    if len(lookup) > 256 or native['face_count'] > 256:
        raise ValueError('Target requires a wider light-pattern format')
    files = {'light_properties.bin': (reference / 'light_states.bin').read_bytes(),
        'light_height_flags.bin': (reference / 'height_flags.bin').read_bytes(),
        'light_face_occlusion.bin': (reference / 'face_occlusion.bin').read_bytes(),
        'light_patterns.bin': bytes(patterns),
        'state_light_patterns.bin': bytes(ids)}
    for name, content in files.items():
        (output / name).write_bytes(content)
    metadata = {'minecraft': '26.1', 'protocol': 775, 'states': native['states'],
        'face_count': native['face_count'], 'pattern_count': len(lookup),
        'heightmap_types': native['heightmap_types'], 'directions': native['directions'],
        'sources': {'client_jar_sha256': JAR_SHA256,
            'version_manifest_sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            'exporter_sha256': hashlib.sha256(java_source.read_bytes()).hexdigest(),
            'native_edges_verified': native['verified_edges'],
            'method': 'Executed26.1 block registry bootstrap and metadata predicates; no world/server/GUI or native world light-engine simulation; ordinary JDK, no REA Evidence'},
        'data_sha256': {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}}
    (output / 'lighting.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
    fixtures = project / 'tests/data/lighting_reference.json'
    fixtures.write_text(json.dumps({'sources': metadata['sources'], 'heightmap_types': native['heightmap_types'],
        'fixtures': native['fixtures']}, indent=2) + '\n', encoding='utf-8')
    (reference / 'dependencies.json').write_text(json.dumps(hashes, indent=2) + '\n', encoding='utf-8')
    print('Compiled', native['states'], 'states,', native['face_count'], 'faces,', len(lookup),
          'patterns;', native['verified_edges'], 'native edge checks;', sum(map(len, files.values())), 'binary bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--minecraft', type=Path, default=Path.home() / 'AppData/Roaming/.minecraft')
    parser.add_argument('--jdk', type=Path, default=Path('C:/Program Files/Java/jdk-26.0.1/bin'))
    parser.add_argument('--reference', type=Path, required=True)
    args = parser.parse_args()
    build(args.minecraft.resolve(), args.jdk.resolve(), args.reference.resolve(), Path(__file__).resolve().parents[1])
