"""Build six generic menu IDs from locally reviewed source references.

Input: protocol.json and reviewed files under container-reference/.
The registry name list is not treated as numeric order (it is alphabetical).
Numeric IDs come from the version-aware prismarine-windows path enabled by the
target feature table, corroborated with Minestom's enum/ordinal contract.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re


def build(source,output):
    reference=source/'container-reference'
    version=json.loads((reference/'26.1-version.json').read_text(encoding='utf-8'))
    if version['minecraftVersion']!='26.1' or version['version']!=775:raise ValueError('unexpected target version')
    features=json.loads((reference/'features.json').read_text(encoding='utf-8'))
    feature=next(f for f in features if f['name']=='village&pillageInventoryWindows')
    if feature['versions']!=['1.14','latest']:raise ValueError('review the target window feature range')
    windows=(reference/'prismarine-windows.js').read_text(encoding='utf-8')
    modern=windows[windows.index('let protocolId = -1'):windows.index("windows['minecraft:generic_3x3']")]
    definitions=re.findall(r"windows\['minecraft:([^']+)'\] = \{ type: protocolId\+\+",modern)
    if definitions!=['inventory',*['generic_9x'+str(i) for i in range(1,7)]]:
        raise ValueError('unexpected version-aware window IDs')
    enum=(reference/'InventoryType.java').read_text(encoding='utf-8')
    entries=re.findall(r'\b([A-Z][A-Z_0-9]+)\((\d+)\)',enum)
    if entries[:6]!=[('CHEST_'+str(i)+'_ROW',str(i*9)) for i in range(1,7)] or 'return ordinal();' not in enum:
        raise ValueError('unexpected menu ID definitions')
    names=json.loads((reference/'registry-menu.json').read_text(encoding='utf-8'))
    if not all('generic_9x'+str(i) in names for i in range(1,7)):
        raise ValueError('target registry lacks a generic menu')
    protocol=json.loads((source/'protocol.json').read_text(encoding='utf-8'))
    if protocol['play']['toClient']['types']['packet_open_window'][1]!=[
        {'name':'windowId','type':'varint'},{'name':'inventoryType','type':'varint'},
        {'name':'windowTitle','type':'anonymousNbt'}]:raise ValueError('unexpected open_window schema')
    metadata={'version':'26.1','protocol':775,'menus':{str(i):i-1 for i in range(1,7)},'max_slots':54,
        'sources':{name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in (
            ('protocol.json',source/'protocol.json'),('26.1-menu-names',reference/'registry-menu.json'),
            ('Minestom-InventoryType.java',reference/'InventoryType.java'),
            ('26.1-version.json',reference/'26.1-version.json'),('features.json',reference/'features.json'),
            ('prismarine-windows.js',reference/'prismarine-windows.js'))},
        'source_urls':[
            'https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/protocol.json',
            'https://github.com/misode/mcmeta/blob/26.1-registries/menu/data.json',
            'https://github.com/Minestom/Minestom/blob/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server/inventory/InventoryType.java',
            'https://github.com/PrismarineJS/prismarine-windows/blob/master/index.js'],
        'notes':'26.1 protocol 775 and registry names; generic menu IDs follow the version-aware prismarine-windows loader enabled by the target features (1.14..latest), corroborated by pinned 26.1.1 Minestom enum ordinals. Alphabetical registry lists are not used as numeric IDs.'}
    output.write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);args=parser.parse_args()
    build(args.source,Path(__file__).resolve().parents[1]/'mcserver/data/containers.json')
