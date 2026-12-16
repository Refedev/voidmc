"""Top-down diagnostic PNG from generated blocks; not a Minecraft screenshot."""
import argparse
from array import array
from collections import Counter
import json
from pathlib import Path
import struct
import sys
import zlib

COLORS={'air':(159,193,223),'stone':(119,124,130),'dirt':(124,93,65),'grass_block':(105,156,64),
    'snowy_grass_block':(209,222,224),'sand':(213,199,142),'gravel':(136,132,124),'water':(52,105,170),
    'bedrock':(76,77,80),'oak_log':(100,79,44),'oak_leaves':(61,119,47),'birch_log':(195,190,166),
    'birch_leaves':(104,146,62),'spruce_log':(81,62,37),'spruce_leaves':(48,97,66),
    'short_grass':(104,155,65),'fern':(83,139,76),'poppy':(183,72,49),'dandelion':(221,192,60),
    'cactus':(75,120,49),'dead_bush':(143,116,57),'snow':(232,239,241),'snow_block':(231,238,240),
    'podzol':(111,84,54),'sandstone':(200,184,132),'coal_ore':(90,91,94),'iron_ore':(143,123,105),
    'acacia_log':(166,105,57),'acacia_leaves':(141,151,54),
    'short_dry_grass':(178,156,82),'tall_dry_grass':(188,163,77),
    'mud':(88,76,66),'clay':(155,158,165),'sugar_cane':(127,176,61),'lily_pad':(61,117,64),
    'firefly_bush':(132,146,52),'blue_orchid':(81,163,197),
    'andesite':(132,135,132),'cobblestone':(123,125,125),'mossy_cobblestone':(91,114,77),
    'granite':(159,119,103),'diorite':(182,182,177),'smooth_sandstone':(207,182,129),
    'moss_carpet':(90,121,51)}
for material in ('oak_log','birch_log','spruce_log','acacia_log'):
    for axis in ('x','z'):
        COLORS[f'{material}_{axis}'] = COLORS[material]
COLORS.update({'seagrass': (71, 164, 87), 'tall_seagrass_upper': (109, 197, 86),
               'kelp_plant': (28, 98, 72), 'cherry_leaves': (240, 169, 187),
               'jungle_leaves': (43, 121, 44), 'dark_oak_leaves': (43, 80, 37),
               'red_sand': (182, 97, 38), 'mycelium': (142, 131, 146)})
for i in range(4):
    COLORS[f'kelp_{20+i}'] = (23, 123 + i*10, 71)
    COLORS[f'sea_pickle_{i+1}'] = (199, 240, 91)
for species, color in (('brain',(243,104,183)), ('tube',(66,103,220)), ('bubble',(159,74,207)),
                       ('fire',(230,66,61)), ('horn',(235,184,42))):
    COLORS[species + '_coral_block'] = color
    COLORS[species + '_coral'] = COLORS[species + '_coral_fan'] = tuple(min(255,c+24) for c in color)
SWAMP_COLORS={'water':(77,119,97),'grass_block':(106,127,66),'short_grass':(117,141,73),'oak_leaves':(72,96,54)}

def png(path,width,height,rgb):
    def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
    scan=b''.join(b'\0'+rgb[y*width*3:(y+1)*width*3] for y in range(height))
    result=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',width,height,8,2,0,0,0))
    result+=chunk(b'tEXt',b'Description\0Generated block/height diagnostic; approximate colors, not Minecraft GUI evidence')
    result+=chunk(b'IDAT',zlib.compress(scan,6))+chunk(b'IEND',b'');path.write_bytes(result)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--project-root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--size',type=int,default=256)
    parser.add_argument('--scale',type=int,default=2);parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--seabed', action='store_true', help='look through water and shade by depth')
    parser.add_argument('--x',type=int,default=-128);parser.add_argument('--z',type=int,default=-128);args=parser.parse_args()
    if not 16<=args.size<=512 or args.size%16 or not 1<=args.scale<=4 or args.x%16 or args.z%16:parser.error('aligned16..512 blocks, scale1..4, aligned origin required')
    sys.path.insert(0,str(args.project_root.resolve()))
    from mcserver import Server,LandscapeGenerator
    from mcserver.world.blocks import AIR_STATES
    server=Server();generator=LandscapeGenerator(args.seed);world=server.create_instance('preview',generator);e=world.encoder
    hidden = set(AIR_STATES)
    if args.seabed:
        hidden.add(generator.materials['water'])
    palette={value:COLORS.get(name,(124,128,120)) for name,value in generator.materials.items()}
    names={value:name for name,value in generator.materials.items()};block_counts=Counter();biome_counts=Counter()
    biome_names={value:name for name,value in getattr(e,'biome_ids',{'minecraft:plains':e.biome_id}).items()}
    heights=array('h',[e.min_y-1])*(args.size*args.size);colors=bytearray(args.size*args.size*3)
    for cz in range(args.z//16,(args.z+args.size)//16):
        for cx in range(args.x//16,(args.x+args.size)//16):
            native=generator.generate(cx,cz,e);sections=sorted(native._sections.items(),reverse=True)
            for z in range(16):
                for x in range(16):
                    state=0;top=e.min_y-1
                    for si,section in sections:
                        for y in range(15,-1,-1):
                            candidate=section.value((y*16+z)*16+x)>>1
                            if candidate not in hidden:state=candidate;top=e.min_y+si*16+y;break
                        if top>=e.min_y:break
                    ox,oz=cx*16+x-args.x,cz*16+z-args.z;index=oz*args.size+ox
                    biome=native.get_biome(x,max(e.min_y,top),z,e.biome_id) if hasattr(native,'get_biome') else e.biome_id
                    biome_name=biome_names[biome];name=names.get(state,str(state))
                    color=palette.get(state,(120,123,126))
                    if biome_name=='minecraft:swamp':color=SWAMP_COLORS.get(name,color)
                    if args.seabed and top < generator.sea_level:
                        depth = generator.sea_level - top
                        tint = min(80, 15 + 6*depth)
                        if 'coral' in name or name.startswith('sea_pickle'):
                            tint //= 2
                        ocean = (15, 129, 150) if biome_name == 'minecraft:warm_ocean' else (24, 86, 136)
                        color = tuple((a*(100-tint) + b*tint)//100 for a,b in zip(color, ocean))
                    heights[index]=top;colors[index*3:index*3+3]=bytes(color)
                    block_counts[name]+=1;biome_counts[biome_name]+=1
    width=args.size*args.scale;output=bytearray()
    for z in range(args.size):
        row=bytearray()
        for x in range(args.size):
            index=z*args.size+x;left=heights[z*args.size+max(0,x-1)];up=heights[max(0,z-1)*args.size+x]
            slope=(left+up-2*heights[index]);shade=max(.62,min(1.12,.94+slope*.055))
            color=bytes(min(255,int(colors[index*3+i]*shade)) for i in range(3));row.extend(color*args.scale)
        output.extend(row*args.scale)
    args.output.parent.mkdir(parents=True,exist_ok=True);png(args.output,width,width,output)
    data={'notice':'Diagnostic top-down generated blocks; approximate colors, not Minecraft GUI screenshot',
        'project':str(args.project_root.resolve()),'seed':args.seed,'origin':[args.x,args.z],'size_blocks':args.size,
        'seabed':args.seabed,'surface_materials':dict(block_counts),'biomes':dict(biome_counts),'image':str(args.output.resolve())}
    args.output.with_suffix('.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8');print(json.dumps(data))

if __name__=='__main__':main()
