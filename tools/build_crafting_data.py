"""Compile target 26.1 recipes; no mcserver import or runtime dependency.

source: protocol/blocks/items JSON, crafting-reference/recipes, effects.json,
source.json + pinned Minestom sources, vitals-reference/item_components.json.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import struct


def vi(value):
    out=bytearray()
    while True:
        byte=value&127;value>>=7;out.append(byte|(128 if value else 0))
        if not value:return bytes(out)


def string(value):
    raw=value.encode('utf-8');return vi(len(raw))+raw


def build(source,output):
    refs=source/'crafting-reference';tags_path=output/'tags.json'
    items=json.loads((source/'items.json').read_text(encoding='utf-8'))
    ids={'minecraft:'+i['name']:i['id'] for i in items};tags=json.loads(tags_path.read_text(encoding='utf-8'))['minecraft:item']
    effects=json.loads((refs/'effects.json').read_text(encoding='utf-8'))
    effect_ids={'minecraft:'+re.sub(r'(?<!^)(?=[A-Z])','_',e['name']).lower():e['id'] for e in effects}
    p=json.loads((source/'protocol.json').read_text(encoding='utf-8'));wire=p['play']['toClient']['types']
    component_ids=p['types']['SlotComponentType'][1]['mappings']
    assert component_ids['53']=='suspicious_stew_effects'
    assert wire['SlotDisplay'][1][0]['type'][1]['mappings']['5']=='item_stack'
    assert p['types']['ItemStackTemplate'][1][0:2]==[{'name':'itemId','type':'varint'},{'name':'itemCount','type':'varint'}]
    groups=[()];group_ids={():0};records=bytearray();patches=[];displays=[];entries=[];names=[];excluded=Counter()
    candidates=[[] for _ in items];recipe_groups={};recipe_categories={'building':0,'redstone':1,'equipment':2,'misc':3}

    def ingredient(value):
        if isinstance(value,list):return tuple(sorted({i for v in value for i in ingredient(v)}))
        if value.startswith('#'):return tuple(sorted(tags[value[1:]]))
        return (ids[value],)
    def token(value):
        resolved=ingredient(value)
        if not resolved:raise ValueError('empty ingredient')
        if resolved not in group_ids:group_ids[resolved]=len(groups);groups.append(resolved)
        return group_ids[resolved]
    def slot_display(group):
        values=groups[group]
        if not values:return b'\0'
        if len(values)==1:return vi(4)+vi(values[0])
        return vi(10)+vi(len(values))+b''.join(vi(4)+vi(i) for i in values)

    digest=hashlib.sha256()
    for path in sorted((refs/'recipes').glob('*.json')):
        raw=path.read_bytes();digest.update(path.name.encode()+b'\0'+raw);recipe=json.loads(raw)
        kind=recipe['type'].removeprefix('minecraft:')
        if kind not in ('crafting_shaped','crafting_shapeless'):excluded[kind]+=1;continue
        result=recipe['result'];components=result.get('components',{});patch=bytearray()
        for key,value in sorted(components.items()):
            if key!='minecraft:suspicious_stew_effects':raise ValueError('unsupported regular result component: '+key)
            payload=vi(len(value))+b''.join(vi(effect_ids[e['id']])+vi(e['duration']) for e in value)
            patch.extend(vi(53)+payload)
        result_id,count=ids[result['id']],result.get('count',1)
        if not 0<count<=items[result_id]['stackSize']:raise ValueError('invalid recipe output size')
        if kind=='crafting_shaped':
            pattern=recipe['pattern'];width=max(map(len,pattern));height=len(pattern)
            if not 1<=width<=3 or not 1<=height<=3 or any(len(row)!=width for row in pattern):raise ValueError('invalid shape')
            cells=[(x,y) for y,row in enumerate(pattern) for x,ch in enumerate(row) if ch!=' ']
            if not cells:raise ValueError('empty shaped recipe')
            x0,x1=min(x for x,y in cells),max(x for x,y in cells)
            y0,y1=min(y for x,y in cells),max(y for x,y in cells)
            pattern=[row[x0:x1+1] for row in pattern[y0:y1+1]];width=x1-x0+1;height=y1-y0+1
            slots=tuple(0 if ch==' ' else token(recipe['key'][ch]) for row in pattern for ch in row);n=sum(bool(v) for v in slots)
        else:
            slots=tuple(token(v) for v in recipe['ingredients']);n=len(slots);width=height=0
            if not 1<=n<=9:raise ValueError('ingredient count exceeds grid')
        recipe_id=len(names);names.append(path.stem);patches.append(vi(len(components))+vi(0)+patch)
        records.extend(struct.pack('<BBBBHB9H',int(kind=='crafting_shaped'),width,height,n,result_id,count,*(slots+(0,)*(9-len(slots)))))
        anchor=min((v for v in slots if v),key=lambda group:len(groups[group]))
        for item_id in groups[anchor]:candidates[item_id].append(recipe_id)
        display=vi(1 if width else 0)+(vi(width)+vi(height) if width else b'')
        display+=vi(len(slots))+b''.join(slot_display(v) for v in slots)
        display+=vi(5)+vi(result_id)+vi(count)+patches[-1]+vi(4)+vi(ids['minecraft:crafting_table'])
        displays.append(display)
        group=recipe.get('group');category=recipe_categories[recipe.get('category','misc')]
        if group is not None and group not in recipe_groups:recipe_groups[group]=len(recipe_groups)
        requirements=[groups[v] for v in slots if v]
        entry=vi(recipe_id)+display+vi(0 if group is None else recipe_groups[group]+1)+vi(category)+b'\x01'+vi(len(requirements))
        entry+=b''.join(vi(len(v)+1)+b''.join(vi(i) for i in v) for v in requirements)+b'\x00'
        entries.append(entry)

    def bank(name,values):
        offsets=[0];data=bytearray()
        for value in values:data.extend(value);offsets.append(len(data))
        (output/(name+'.bin')).write_bytes(struct.pack('<'+'I'*len(offsets),*offsets)+data)
    output.mkdir(exist_ok=True)
    (output/'crafting_recipes.bin').write_bytes(records)
    bank('crafting_ingredients',(struct.pack('<H',len(v))+struct.pack('<'+'H'*len(v),*v) for v in groups))
    bank('crafting_candidates',(struct.pack('<'+'H'*len(v),*v) for v in candidates))
    bank('crafting_patches',patches);bank('crafting_displays',displays)
    bank('crafting_names',(v.encode('utf-8') for v in names))
    # Remainders of the regular built-in recipes. This is not use_remainder:
    # potion consumption, for example, must not define a crafting remainder.
    remainder={ids['minecraft:milk_bucket']:ids['minecraft:bucket'],ids['minecraft:honey_bottle']:ids['minecraft:glass_bottle']}
    (output/'crafting_remainders.bin').write_bytes(b''.join(struct.pack('<HH',a,b) for a,b in sorted(remainder.items())))
    batches=[]
    for at in range(0,len(entries),64):batches.append(vi(len(entries[at:at+64]))+b''.join(entries[at:at+64])+bytes((at==0,)))
    bank('crafting_book',batches)
    enum_source=(source/'container-reference/InventoryType.java').read_text(encoding='utf-8')
    enum_body=enum_source.split('public enum InventoryType {',1)[1].split(';',1)[0]
    menu_id=re.findall(r'^\s*([A-Z_0-9]+)\(',enum_body,flags=re.MULTILINE).index('CRAFTING')
    assert menu_id==12
    station=next(b for b in json.loads((source/'blocks.json').read_text(encoding='utf-8')) if b['name']=='crafting_table')
    assert station['minStateId']==station['maxStateId']
    metadata={'version':'26.1','protocol':775,'format':1,'recipes':len(names),'ingredient_groups':len(groups),
        'items':len(items),'record_size':25,'book_batches':len(batches),'excluded_recipe_types':dict(excluded),
        'crafting_menu':menu_id,'station_state':station['defaultState'],'effect_count':len(effects),'recipe_sources_sha256':digest.hexdigest(),
        'sources':{name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in
            ('protocol.json','items.json','crafting-reference/effects.json','crafting-reference/source.json','container-reference/InventoryType.java')},
        'tags_sha256':hashlib.sha256(tags_path.read_bytes()).hexdigest(),
        'source_urls':['https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1',
            'https://github.com/misode/mcmeta/tree/26.1-data/data/minecraft/recipe'],
        'minestom_sources':json.loads((refs/'minestom_sources.json').read_text(encoding='utf-8'))}
    (output/'crafting.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(names),'recipes,',len(groups),'ingredient groups and',len(batches),'book batches; excluded:',dict(excluded))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);args=parser.parse_args()
    build(args.source,Path(__file__).resolve().parents[1]/'mcserver/data')
