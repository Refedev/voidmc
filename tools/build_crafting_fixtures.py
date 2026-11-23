"""Independent 26.1 wire fixtures; standard struct/VarInt only, no mcserver."""
import argparse
import hashlib
import json
from pathlib import Path


def vi(value):
    out=bytearray()
    while True:
        byte=value&127;value>>=7;out.append(byte|(128 if value else 0))
        if not value:return bytes(out)


def main(source):
    raw=(source/'protocol.json').read_bytes();p=json.loads(raw);ids={}
    expected={
        'craft_recipe_request':[('windowId','ContainerID'),('recipeId','varint'),('makeAll','bool')],
        'recipe_book':[('bookId','varint'),('bookOpen','bool'),('filterActive','bool')],
        'displayed_recipe':[('recipeId','varint')],
        'craft_recipe_response':[('windowId','ContainerID'),('recipeDisplay','RecipeDisplay')],
        'recipe_book_settings':[('crafting','RecipeBookSetting'),('furnace','RecipeBookSetting'),('blast','RecipeBookSetting'),('smoker','RecipeBookSetting')],
        'declare_recipes':[('recipes',None),('stoneCutterRecipes',None)]}
    for direction in ('toServer','toClient'):
        types=p['play'][direction]['types'];mapping=types['packet'][1][0]['type'][1]['mappings']
        for key,value in mapping.items():
            if value in (*expected,'recipe_book_add'):ids[value]=int(key,16)
            if value in expected:
                fields=types['packet_'+value][1]
                assert [(f['name'],f['type'] if isinstance(f['type'],str) else None) for f in fields]==expected[value]
    items={i['name']:i['id'] for i in json.loads((source/'items.json').read_text())}
    # One explicit target SlotDisplay ItemStackTemplate: id precedes count.
    ingredient=vi(4)+vi(items['oak_log']);result=vi(5)+vi(items['oak_planks'])+vi(4)+b'\0\0'
    display=vi(0)+vi(1)+ingredient+result+vi(4)+vi(items['crafting_table'])
    entry=vi(300)+display+vi(0)+vi(0)+b'\x01'+vi(1)+vi(2)+vi(items['oak_log'])+b'\x03'
    cases=[{'class':'CraftRecipeRequest','name':'craft_recipe_request','direction':'toServer','args':{'window':300,'recipe':700,'make_all':True},'hex':(vi(300)+vi(700)+b'\x01').hex()},
        {'class':'RecipeBookState','name':'recipe_book','direction':'toServer','args':{'book':2,'open':True,'filtering':False},'hex':'020100'},
        {'class':'RecipeSeen','name':'displayed_recipe','direction':'toServer','args':{'recipe':300},'hex':vi(300).hex()},
        {'class':'RecipeBookSettings','name':'recipe_book_settings','direction':'toClient','args':{'flags':165},'hex':'0100010000010001'},
        {'class':'RecipeProperties','name':'declare_recipes','direction':'toClient','args':{},'hex':'0000'},
        {'class':'RecipeBookAdd','name':'recipe_book_add','direction':'toClient','args':{'body':(vi(1)+entry+b'\x01').hex()},'hex':(vi(1)+entry+b'\x01').hex()},
        {'class':'CraftRecipeGhost','name':'craft_recipe_response','direction':'toClient','args':{'window':300,'display':display.hex()},'hex':(vi(300)+display).hex()}]
    for row in cases:row['id']=ids[row['name']]
    result={'source_url':'https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/protocol.json',
        'source_sha256':hashlib.sha256(raw).hexdigest(),'method':'independent target field assertions and explicit reference bytes; no project import',
        'cases':cases,'sample_book':(vi(1)+entry+b'\x01').hex(),'sample_items':{k:items[k] for k in ('oak_log','oak_planks','crafting_table')}}
    target=Path(__file__).resolve().parents[1]/'tests/data/crafting_wire.json'
    target.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);main(parser.parse_args().source)
