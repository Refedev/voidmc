"""Compile vanilla 26.1 block tables for player mining with canonical tools.

No enchantments or block-entity component adapter exists in the current model.
Those context values are explicit defaults, never inferred from item names.
Programs stay encoded at runtime; no persistent per-table JSON/object tree.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct


def tlv(payload):return struct.pack('<H',len(payload))+payload
def text(value):
    raw=value.encode('utf-8')
    if len(raw)>255:raise ValueError('loot identifier too long')
    return bytes((len(raw),))+raw


class Compiler:
    def __init__(self,source,tags):
        self.blocks=json.loads((source/'blocks.json').read_text(encoding='utf-8'))
        self.by_name={'minecraft:'+b['name']:b for b in self.blocks}
        self.items={'minecraft:'+i['name']:i['id'] for i in json.loads((source/'items.json').read_text(encoding='utf-8'))}
        self.tags=tags;self.special=set()
    def states(self,block_name,properties):
        block=self.by_name[block_name];mask=bytearray((block['maxStateId']-block['minStateId']+8)//8)
        for state in range(block['minStateId'],block['maxStateId']+1):
            offset=state-block['minStateId'];values={}
            for prop in reversed(block['states']):
                value=offset%prop['num_values'];offset//=prop['num_values']
                values[prop['name']]=str(value==0).lower() if prop['type']=='bool' else str(prop['values'][value])
            if all(values.get(k)==str(v).lower() for k,v in properties.items()):
                local=state-block['minStateId'];mask[local>>3]|=1<<(local&7)
        return tlv(b'\x06'+struct.pack('<HH',block['minStateId'],len(mask))+mask)
    def condition(self,node):
        kind=node['condition'].removeprefix('minecraft:')
        if kind=='survives_explosion':return tlv(b'\x01')  # player mining: no explosion parameter
        if kind=='block_state_property':return self.states(node['block'],node['properties'])
        if kind=='match_tool':
            pred=node['predicate'];enchant=pred.get('predicates',{}).get('minecraft:enchantments')
            if enchant:
                if not all(e.get('levels',{}).get('min',0)>=1 for e in enchant):raise ValueError('unsupported zero-level enchant predicate')
                return tlv(b'\x00')  # all canonical stacks are unenchanted in this stage
            if set(pred)-{'items'}:raise ValueError('unhandled tool predicate: '+str(pred))
            value=pred.get('items')
            if value is None:return tlv(b'\x01')
            values=value if isinstance(value,list) else [value];ids=set()
            for name in values:
                ids.update(self.tags['minecraft:item'][name[1:]] if name.startswith('#') else (self.items[name],))
            return tlv(b'\x05'+struct.pack('<H',len(ids))+b''.join(struct.pack('<H',i) for i in sorted(ids)))
        if kind in ('any_of','all_of'):
            children=[self.condition(child) for child in node['terms']]
            return tlv(bytes((3 if kind=='any_of' else 2,len(children)))+b''.join(children))
        if kind=='inverted':return tlv(b'\x04'+self.condition(node['term']))
        if kind=='table_bonus':
            if node['enchantment']!='minecraft:fortune':raise ValueError('unsupported loot enchantment')
            return tlv(b'\x07'+struct.pack('<f',node['chances'][0]))
        if kind=='random_chance':return tlv(b'\x07'+struct.pack('<f',node['chance']))
        if kind=='entity_properties' and node['entity']=='this' and node['predicate']=={}:return tlv(b'\x01')
        if kind=='location_check':
            block=node['predicate']['block']
            if not isinstance(block['blocks'],str) or block['blocks'].startswith('#'):raise ValueError('unsupported location block predicate')
            offsets=tuple(node.get('offset'+axis,0) for axis in ('X','Y','Z'))
            return tlv(b'\x08'+struct.pack('<bbb',*offsets)+self.states(block['blocks'],block.get('state',{})))
        raise ValueError('unhandled loot condition: '+kind)
    def conditions(self,nodes):
        children=[self.condition(n) for n in nodes]
        return tlv(b'\x01') if not children else children[0] if len(children)==1 else tlv(bytes((2,len(children)))+b''.join(children))
    def number(self,value):
        if isinstance(value,(int,float)):return tlv(b'\x0a'+struct.pack('<f',value))
        kind=value['type'].removeprefix('minecraft:')
        if kind=='uniform':return tlv(b'\x0b'+struct.pack('<ff',value['min'],value['max']))
        if kind=='binomial':return tlv(b'\x0c'+struct.pack('<ff',value['n'],value['p']))
        raise ValueError('unhandled loot number: '+kind)
    def functions(self,nodes):
        functions=[]
        for node in nodes:
            kind=node['function'].removeprefix('minecraft:');condition=self.conditions(node.get('conditions',()))
            if kind=='explosion_decay':continue
            if kind=='copy_components':
                if node['source']!='block_entity':raise ValueError('unexpected component source')
                continue  # current world has no block-entity component adapter
            if kind=='set_count':body=b'\x14'+condition+bytes((node.get('add',False),))+self.number(node['count'])
            elif kind=='limit_count':
                limit=node['limit']
                if isinstance(limit,(int,float)):limit={'min':limit,'max':limit}
                body=b'\x15'+condition+struct.pack('<ff',limit.get('min',-2147483648.),limit.get('max',2147483647.))
            elif kind=='apply_bonus':
                if node['enchantment']!='minecraft:fortune':raise ValueError('unexpected bonus enchantment')
                formula=node['formula'].removeprefix('minecraft:')
                if formula in ('ore_drops','uniform_bonus_count'):continue  # fortune = 0
                if formula!='binomial_with_bonus_count':raise ValueError('unexpected bonus formula')
                parameters=node['parameters'];body=b'\x16'+condition+struct.pack('<Bf',parameters['extra'],parameters['probability'])
            elif kind=='copy_state':
                names=node['properties'];body=b'\x17'+condition+bytes((len(names),))+b''.join(text(n) for n in names)
            else:raise ValueError('unhandled loot function: '+kind)
            functions.append(tlv(body))
        if len(functions)>255:raise ValueError('function bound exceeded')
        return bytes((len(functions),))+b''.join(functions)
    def entry(self,node):
        kind=node['type'].removeprefix('minecraft:')
        condition=self.conditions(node.get('conditions',()));functions=self.functions(node.get('functions',()))
        if kind=='item':body=b'\x28'+condition+functions+struct.pack('<H',self.items[node['name']])
        elif kind=='alternatives':body=b'\x29'+condition+functions+bytes((len(node['children']),))+b''.join(self.entry(n) for n in node['children'])
        elif kind=='dynamic':
            self.special.add(node['name']);body=b'\xff'+condition+functions+text(node['name'])
        else:raise ValueError('unhandled loot entry: '+kind)
        return tlv(body)
    def table(self,node):
        pools=node.get('pools',());body=bytearray((len(pools),));body.extend(self.functions(node.get('functions',())))
        for pool in pools:
            if pool.get('bonus_rolls',0)!=0 or len(pool['entries'])!=1:raise ValueError('unexpected 26.1 block pool shape')
            body.extend(self.number(pool['rolls']));body.extend(self.conditions(pool.get('conditions',())))
            body.extend(self.functions(pool.get('functions',())));body.extend(self.entry(pool['entries'][0]))
        return bytes(body)


def build(source,output,tags_path):
    compiler=Compiler(source,json.loads(tags_path.read_text(encoding='utf-8')))
    root=source/'survival-reference/block_loot';blob=bytearray();index=bytearray();cache={};tables=0
    digest=hashlib.sha256()
    for file in sorted(root.glob('*.json')):digest.update(file.name.encode()+b'\0'+file.read_bytes())
    for block in compiler.blocks:
        file=root/(block['name']+'.json');node=json.loads(file.read_text(encoding='utf-8')) if file.exists() else {'pools':[]}
        if file.exists():tables+=1
        program=compiler.table(node)
        if program not in cache:cache[program]=(len(blob),len(program));blob.extend(program)
        index.extend(struct.pack('<II',*cache[program]))
    (output/'block_loot.bin').write_bytes(blob);(output/'block_loot_index.bin').write_bytes(index)
    metadata_path=output/'survival.json';metadata=json.loads(metadata_path.read_text(encoding='utf-8'))
    metadata.update(loot_format=1,loot_tables=tables,loot_programs=len(cache),loot_program_bytes=len(blob),
        loot_sources_sha256=digest.hexdigest(),loot_archive=json.loads((source/'survival-reference/source.json').read_text(encoding='utf-8')),
        dynamic_loot_requires_adapter=sorted(compiler.special),loot_context='player mining; unenchanted tools; no block-entity components/explosion parameter')
    metadata_path.write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    print('Compiled',tables,'block loot tables into',len(blob),'program bytes and',len(index),'index bytes')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);parser.add_argument('--tags',type=Path);args=parser.parse_args()
    output=Path(__file__).resolve().parents[1]/'mcserver/data';build(args.source,output,args.tags or output/'tags.json')
