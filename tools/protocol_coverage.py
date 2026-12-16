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
        lines = [
            '# Protokol envanteri', '',
            '[VoidMC](README.md) · [Oynanış kapsamı](GAMEPLAY_ROADMAP.md) · [Kaynak veri](mcserver/data/protocol_support.json)', '',
            f"Minecraft Java **{MINECRAFT_VERSION}** · Protokol **{PROTOCOL_VERSION}** · "
            f"**{summary['registered_codecs']} / {len(rows)}** paket için kayıtlı kodlayıcı veya çözücü.", '',
            'Bu sayı yalnızca paket biçimlerini kapsar. Oynanış desteğini değerlendirirken durum ve sınırları birlikte okuyun.', '',
            '| Aşama | Kayıtlı | Toplam |', '| --- | ---: | ---: |',
        ]
        groups = {}
        for row in rows:
            groups.setdefault((row['state'], row['direction']), []).append(row)
        for (state, direction), group in groups.items():
            count = sum(row['codec'] is not None for row in group)
            lines.append(f'| [{state} · {direction}](#{state}-{direction}) | {count} | {len(group)} |')
        lines.extend([
            '', '`serverbound` istemciden sunucuya, `clientbound` sunucudan istemciye giden paketleri gösterir.',
            '', '| Durum | Sayı | Anlamı |', '| --- | ---: | --- |',
        ])
        labels = {
            'implemented': 'Belirtilen davranış uygulanmış',
            'module': 'İsteğe bağlı modüle bağlı',
            'partial': 'Davranışın bir bölümü destekleniyor',
            'transport': 'Bağlantı veya veri aktarımı',
            'codec_only': 'Yalnız paket biçimi kayıtlı',
            'ignored': 'Paket işlenmeden geçiliyor',
            'unimplemented': 'Paket biçimi kayıtlı değil',
        }
        for status, count in summary['status_counts'].items():
            lines.append(f'| `{status}` | {count} | {labels[status]} |')
        lines.extend(['', 'Tabloyu yenilemek için `python tools/protocol_coverage.py --format markdown --output PROTOCOL_COVERAGE.md` çalıştırın.'])
        for (state, direction), group in groups.items():
            lines.extend(['', f'## {state} {direction}', '',
                          '| ID | Paket | Codec | Durum | Davranış ve sınırlar |',
                          '| --- | --- | --- | --- | --- |'])
            for row in group:
                notes = ' '.join(filter(None, (row['behavior'], row['limits']))).replace('|', '&#124;')
                lines.append(f"| {row['id']} | `{row['name']}` | {row['codec'] or '—'} | {row['status']} | {notes} |")
        text = '\n'.join(lines) + '\n'
    if args.output: args.output.write_text(text, encoding='utf-8', newline='\n')
    else: print(text)


if __name__=='__main__': main()
