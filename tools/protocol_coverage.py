"""Report wire-codec registration separately from declared behavior coverage.

This is an inventory, not a functional validator and not a percentage of vanilla.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcserver.protocol.packet import lookup
from mcserver.protocol.packet_ids import PACKET_NAMES, MINECRAFT_VERSION, PROTOCOL_VERSION
from mcserver.protocol.state import State, Direction
from mcserver.protocol import packets  # populate the wire registry


def collect():
    root=Path(__file__).resolve().parents[1]
    manifest=json.loads((root/'mcserver/data/protocol_support.json').read_text(encoding='utf-8'))
    rows=[]
    for state in State:
        for direction in Direction:
            for pid,name in PACKET_NAMES[state.value][direction.value].items():
                codec=lookup(state,direction,pid)
                key=f'{state.value}/{direction.value}/{name}'
                behavior=manifest.get(key,{})
                if behavior and codec is None:
                    raise ValueError('manifest declares behavior without a codec: '+key)
                rows.append({'state':state.value,'direction':direction.value,'id':f'0x{pid:02x}','name':name,
                             'codec':codec.__name__ if codec else None,
                             'status':behavior.get('status','codec_only' if codec else 'unimplemented'),
                             'behavior':behavior.get('behavior',''), 'limits':behavior.get('limits','')})
    unknown=set(manifest)-{f"{r['state']}/{r['direction']}/{r['name']}" for r in rows}
    if unknown: raise ValueError('unknown manifest keys: '+', '.join(sorted(unknown)))
    return rows


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--format',choices=('json','markdown'),default='json')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    rows=collect()
    summary={'minecraft':MINECRAFT_VERSION,'protocol':PROTOCOL_VERSION,'packet_table_entries':len(rows),
             'registered_codecs':sum(r['codec'] is not None for r in rows),'status_counts':dict(Counter(r['status'] for r in rows))}
    if args.format=='json':
        text=json.dumps({'summary':summary,'notice':'Declared behavior inventory, not functional proof or vanilla completeness; read limits and tests','packets':rows},indent=2)
    else:
        lines=['# Protocol coverage inventory', '', f'Minecraft {MINECRAFT_VERSION}, protocol {PROTOCOL_VERSION}.', '',
               f"Registered wire codecs: {summary['registered_codecs']} / {len(rows)} packet table entries.", '',
               '**This is not a vanilla completeness percentage.** A codec, an ACK-only response and a full game behavior are different things.', '',
               'Behavior statuses are declared scope; only the corresponding tests establish their tested scenarios.', '',
               '| State | Direction | ID | Packet | Codec | Status | Behavior / limits |',
               '| --- | --- | --- | --- | --- | --- | --- |']
        for r in rows:
            notes=(r['behavior']+'; '+r['limits']).strip('; ')
            lines.append(f"| {r['state']} | {r['direction']} | {r['id']} | {r['name']} | {r['codec'] or '—'} | {r['status']} | {notes} |")
        text='\n'.join(lines)+'\n'
    if args.output: args.output.write_text(text,encoding='utf-8')
    else: print(text)


if __name__=='__main__': main()
