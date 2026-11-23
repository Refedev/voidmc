"""Compile exact 26.1 cooking recipes and statically verified fuel rules."""
import argparse
from collections import Counter
import hashlib,json,re,struct
from pathlib import Path

ROW=struct.Struct('<BHHBfH')
KINDS=('smelting','blasting','smoking')
STATIONS=('furnace','blast_furnace','smoker')


def vi(value):
    out=bytearray()
    while value>=128:out.append((value&127)|128);value>>=7
    out.append(value);return bytes(out)
def string(value):
    raw=value.encode('utf-8');return vi(len(raw))+raw


def fuel_rules(text):
    """Interpret only the straight-line arithmetic in native vanillaBurnTimes."""
    method=text[text.index('public static net.minecraft.world.level.block.entity.FuelValues vanillaBurnTimes(net.minecraft.core.HolderLookup$Provider, net.minecraft.world.flag.FeatureFlagSet, int);'):]
    result=[];reference=None;stack=[]
    for line in method.splitlines():
        match=re.match(r'\s*\d+: (\w+)\s*(.*?)\s*(?:// (.*))?$',line)
        if not match:continue
        op,arg,comment=match.groups();comment=comment or ''
        if op=='getstatic':
            field=re.search(r'/(Items|Blocks|ItemTags)\.(\w+):',comment)
            if field is None:raise ValueError('unexpected fuel field '+line)
            if reference is not None or stack:raise ValueError('fuel expression did not finish')
            reference=('tag' if field[1]=='ItemTags' else 'item',field[2].lower())
        elif op=='iload_2':stack.append(200)
        elif op.startswith('iconst_'):stack.append(int(op[7:]))
        elif op in ('bipush','sipush'):stack.append(int(arg))
        elif op in ('imul','idiv','iadd','isub'):
            right,left=stack.pop(),stack.pop()
            stack.append({'imul':lambda:left*right,'idiv':lambda:left//right,'iadd':lambda:left+right,'isub':lambda:left-right}[op]())
        elif op=='invokevirtual' and '$Builder.add:' in comment:
            if reference is None or len(stack)!=1:raise ValueError('invalid native fuel add')
            result.append(('add',*reference,stack.pop()));reference=None
        elif op=='invokevirtual' and '$Builder.remove:' in comment:
            if reference is None or stack:raise ValueError('invalid native fuel removal')
            result.append(('remove',*reference,0));reference=None
        elif op in ('new','dup','aload_0','aload_1','invokespecial','areturn'):continue
        elif op=='invokevirtual' and '$Builder.build:' in comment:continue
        else:raise ValueError('unsupported native fuel instruction '+line)
    if reference is not None or stack or result[-1][:3]!=('remove','tag','non_flammable_wood'):
        raise ValueError('unexpected native fuel rule termination')
    return result


def build(reference,output):
    refs=reference/'processing-reference';source=json.loads((refs/'sources.json').read_text(encoding='utf-8'))
    assert source['minecraft']=='26.1' and source['protocol']==775
    raw=(reference/'items.json').read_bytes();items=json.loads(raw);ids={'minecraft:'+row['name']:row['id'] for row in items}
    tags_raw=(output/'tags.json').read_bytes();tags=json.loads(tags_raw)['minecraft:item']
    rules=fuel_rules((refs/'FuelValues.javap.txt').read_text(encoding='utf-8'));fuels=[0]*len(items)
    for operation,kind,name,duration in rules:
        selected=tags['minecraft:'+name] if kind=='tag' else (ids['minecraft:'+name],)
        for identity in selected:fuels[identity]=duration if operation=='add' else 0
    assert fuels[ids['minecraft:lava_bucket']]==20000 and fuels[ids['minecraft:coal']]==1600
    assert fuels[ids['minecraft:crimson_planks']]==0 and fuels[ids['minecraft:bamboo']]==50
    p=json.loads((reference/'protocol.json').read_text(encoding='utf-8'));wire=p['play']['toClient']['types']
    assert wire['SlotDisplay'][1][0]['type'][1]['mappings']['1']=='any_fuel'
    assert wire['RecipeDisplay'][1][0]['type'][1]['mappings']['2']=='furnace'
    furnace=wire['RecipeDisplay'][1][1]['type'][1]['fields']['furnace'][1]
    assert [row['type'] for row in furnace]==['SlotDisplay']*4+['varint','f32']
    assert wire['packet_craft_progress_bar'][1]==[{'name':'windowId','type':'ContainerID'},{'name':'property','type':'i16'},{'name':'value','type':'i16'}]
    menus_text=(refs/'MenuType.javap.txt').read_text(encoding='utf-8').split('static {};',1)[1]
    menu_names=re.findall(r'// String (\w+)',menus_text);menus={name:index for index,name in enumerate(menu_names)}
    assert menus['crafting']==12 and all(name in menus for name in STATIONS)
    categories=wire['packet_recipe_book_add'][1][0]['type'][1]['type'][1][0]['type'][1][3]['type'][1]['mappings']
    categories={name:int(index) for index,name in categories.items()}
    recipe_paths=sorted((reference/'crafting-reference/recipes').glob('*.json'))
    all_recipes=[(path.stem,json.loads(path.read_bytes())) for path in recipe_paths]
    normal=[row for name,row in all_recipes if row['type'] in ('minecraft:crafting_shaped','minecraft:crafting_shapeless')]
    offset=len(normal);group_base=len({row['group'] for row in normal if 'group' in row})
    groups={};names=[];records=bytearray();ingredient_groups=[];ingredient_ids={};displays=[];entries=[]
    candidates=[[0]*len(items) for _ in KINDS];counts=Counter();book_groups={}
    def ingredient(value):
        if isinstance(value,list):return tuple(sorted({identity for v in value for identity in ingredient(v)}))
        return tuple(sorted(tags[value[1:]])) if value.startswith('#') else (ids[value],)
    def slot(values):
        if len(values)==1:return vi(4)+vi(values[0])
        return vi(10)+vi(len(values))+b''.join(vi(4)+vi(identity) for identity in values)
    for name,row in all_recipes:
        kind=row['type'].removeprefix('minecraft:')
        if kind not in KINDS:continue
        which=KINDS.index(kind);values=ingredient(row['ingredient'])
        if not values:raise ValueError('empty cooking ingredient')
        if values not in ingredient_ids:ingredient_ids[values]=len(ingredient_groups);ingredient_groups.append(values)
        group=ingredient_ids[values];result=row['result']
        if result.get('components'):raise ValueError('unhandled cooking result components')
        item,count=ids[result['id']],result.get('count',1);duration=row.get('cookingtime',200)
        experience=row.get('experience',0.);index=len(names);names.append(name);counts[kind]+=1
        records.extend(ROW.pack(which,group,item,count,experience,duration))
        for value in values:
            if candidates[which][value]:raise ValueError('ambiguous cooking ingredient '+name)
            candidates[which][value]=index+1
        display=vi(2)+slot(values)+vi(1)+vi(5)+vi(item)+vi(count)+b'\0\0'+vi(4)+vi(ids['minecraft:'+STATIONS[which]])+vi(duration)+struct.pack('>f',experience)
        displays.append(display);recipe_group=row.get('group');gkey=(which,recipe_group)
        if recipe_group is not None and gkey not in book_groups:book_groups[gkey]=group_base+len(book_groups)
        category=('furnace_'+row.get('category','misc')) if which==0 else ('blast_furnace_'+('blocks' if row.get('category')=='blocks' else 'misc')) if which==1 else 'smoker_food'
        entries.append(vi(offset+index)+display+vi(book_groups[gkey]+1 if recipe_group is not None else 0)+vi(categories[category])+b'\1\1'+vi(len(values)+1)+b''.join(vi(i) for i in values)+b'\0')
    def bank(name,values):
        offsets=[0];payload=bytearray()
        for value in values:payload.extend(value);offsets.append(len(payload))
        (output/(name+'.bin')).write_bytes(struct.pack('<'+'I'*len(offsets),*offsets)+payload)
    output.mkdir(exist_ok=True)
    (output/'processing_recipes.bin').write_bytes(records)
    (output/'processing_fuels.bin').write_bytes(struct.pack('<'+'H'*len(fuels),*fuels))
    (output/'processing_candidates.bin').write_bytes(b''.join(struct.pack('<'+'H'*len(row),*row) for row in candidates))
    bank('processing_ingredients',(struct.pack('<H',len(row))+struct.pack('<'+'H'*len(row),*row) for row in ingredient_groups))
    bank('processing_names',(name.encode('utf-8') for name in names));bank('processing_displays',displays)
    batches=[vi(len(entries[at:at+64]))+b''.join(entries[at:at+64])+b'\0' for at in range(0,len(entries),64)]
    bank('processing_book',batches)
    sets=[(STATIONS[which]+'_input',tuple(i for i,value in enumerate(row) if value)) for which,row in enumerate(candidates)]
    props=vi(len(sets))+b''.join(string('minecraft:'+key)+vi(len(values))+b''.join(vi(value) for value in values) for key,values in sets)+b'\0'
    (output/'processing_properties.bin').write_bytes(props)
    metadata={'format':1,'minecraft':'26.1','protocol':775,'recipes':len(names),'recipe_types':dict(counts),'kinds':list(KINDS),
        'stations':list(STATIONS),'menus':{name:menus[name] for name in STATIONS},'display_offset':offset,
        'record_size':ROW.size,'items':len(items),'fuel_items':sum(bool(value) for value in fuels),
        'ingredient_groups':len(ingredient_groups),'book_batches':len(batches),'fuel_rules':rules,
        'bucket':ids['minecraft:bucket'],'lava_bucket':ids['minecraft:lava_bucket'],'water_bucket':ids['minecraft:water_bucket'],
        'wet_sponge':ids['minecraft:wet_sponge'],
        'sources':{'native':source,'tags_sha256':hashlib.sha256(tags_raw).hexdigest(),'items_sha256':hashlib.sha256(raw).hexdigest(),
            'protocol_sha256':hashlib.sha256((reference/'protocol.json').read_bytes()).hexdigest(),
            'recipes_sha256':hashlib.sha256(b''.join(path.name.encode()+b'\0'+path.read_bytes() for path in recipe_paths)).hexdigest()},
        'urls':['https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1','https://github.com/misode/mcmeta/tree/26.1-data/data/minecraft/recipe']}
    (output/'processing.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    print(f'{len(names)} cooking recipes {dict(counts)}, {metadata["fuel_items"]} fuel items; menus {metadata["menus"]}')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path);args=parser.parse_args()
    build(args.reference,Path(__file__).resolve().parents[1]/'mcserver/data')
