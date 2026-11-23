"""Compile the explicitly supplied 26.1 registry, never fetch at runtime."""
import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('reference',type=Path)
    parser.add_argument('--output',type=Path,default=Path('mcserver/data/living_entities.json'))
    args=parser.parse_args();raw=args.reference.read_bytes();entries=json.loads(raw)
    rows=[]
    for entry in entries:
        keys=entry['metadataKeys']
        if 'health' not in keys or entry['name']=='player':continue
        assert keys.index('health')==9 and keys.index('pose')==6 and keys.index('no_gravity')==5
        rows.append([entry['name'],entry['id'],entry['width'],entry['height']])
    result={'version':'26.1','protocol':775,
            'source':'https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/entities.json',
            'sha256':hashlib.sha256(raw).hexdigest(),'types':rows}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    print(f'{len(rows)} living entity types, {args.output.stat().st_size} bytes')


if __name__=='__main__':main()
