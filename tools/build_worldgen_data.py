"""Compile selected terrain states from the exact26.1 block-state table."""
import argparse,hashlib,json
from pathlib import Path

NAMES=('air','stone','dirt','grass_block','sand','gravel','water','bedrock','oak_log','oak_leaves','short_grass','poppy','dandelion',
    'birch_log','birch_leaves','spruce_log','spruce_leaves','fern','dead_bush','cactus','snow','snow_block','podzol','sandstone','coal_ore','iron_ore',
    'acacia_log','acacia_leaves','short_dry_grass','tall_dry_grass','mud','clay','sugar_cane','lily_pad','firefly_bush','blue_orchid')

def main(reference,output):
    raw=(reference/'blocks.json').read_bytes();blocks=json.loads(raw);by_name={row['name']:row for row in blocks}
    def state(name,**props):
        block=by_name[name]
        if not props:return block['defaultState']
        offset=0
        for prop in block['states']:
            value=props[prop['name']]
            ordinal=(0 if value else 1) if prop['type']=='bool' else prop['values'].index(str(value))
            offset=offset*prop['num_values']+ordinal
        return block['minStateId']+offset
    minerals = ('coal', 'copper', 'iron', 'gold', 'redstone', 'lapis', 'diamond', 'emerald')
    geology = {name: state(name) for name in ('deepslate', *(
        prefix + mineral + '_ore' for prefix in ('', 'deepslate_') for mineral in minerals))}
    materials={name:state(name) for name in NAMES}
    for leaf in ('oak_leaves','birch_leaves','spruce_leaves','acacia_leaves'):
        materials[leaf]=state(leaf,distance=7,persistent=True,waterlogged=False)
    materials['snowy_grass_block']=state('grass_block',snowy=True)
    for name in ('andesite','cobblestone','mossy_cobblestone','granite','diorite','smooth_sandstone','moss_carpet'):
        materials[name]=state(name)
    for log in ('oak_log','birch_log','spruce_log','acacia_log'):
        for axis in ('x','z'):
            materials[f'{log}_{axis}']=state(log,axis=axis)
    geology.update({name:state(name) for name in ('tuff','calcite','dripstone_block')})
    metadata={'minecraft':'26.1','protocol':775,'materials':materials,'geology':geology,
        'sources':{'blocks_sha256':hashlib.sha256(raw).hexdigest(),
            'protocol_sha256':hashlib.sha256((reference/'protocol.json').read_bytes()).hexdigest()},
        'source_url':'https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1'}
    output.write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    print('Compiled',len(materials),'verified terrain states')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path);args=parser.parse_args()
    main(args.reference,Path(__file__).resolve().parents[1]/'mcserver/data/worldgen.json')
