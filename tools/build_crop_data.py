"""Export 26.1 crop items, tilling outcomes and native interaction fixtures."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from build_passive_spawning import digest, run_probe
from build_shore_fixtures import expand_tag


def build(minecraft, java, reference, project):
    exporter = project/'tools/ExportCrops.java'
    jar = run_probe(minecraft,java,reference,exporter)
    raw = reference/'native-farming.txt'
    seeds, hoes = {}, {}
    till, meals, support, fruit, bush, washable, growth = [], [], [], [], [], [], []
    output = {}
    for line in raw.read_text(encoding='utf-8').splitlines():
        match line.split():
            case ['seed', name, item, block, state, count]:
                seeds[name.removeprefix('minecraft:')] = [int(item), block.removeprefix('minecraft:'), int(state), int(count)]
            case ['hoe', item, durability]:
                hoes[int(item)] = int(durability)
            case ['till', ground, face, blocked, result, state, sound]:
                till.append([ground.removeprefix('minecraft:'),face,blocked=='true',result,int(state),sound=='true'])
            case ['meal', plant, old, draw, new, count, result, particles]:
                meals.append([plant.removeprefix('minecraft:'),int(old),int(draw),int(new),int(count),result,particles=='true'])
            case ['support', plant, light, soil, allowed]:
                support.append([plant.removeprefix('minecraft:'),int(light),soil.removeprefix('minecraft:'),allowed=='true'])
            case ['fruit', stem, direction, light, state, product]:
                fruit.append([stem.removeprefix('minecraft:'),int(direction),int(light),int(state),int(product)])
            case ['bush', mask, success, direction]:
                bush.append([int(mask),success=='true',int(direction)])
            case ['wash', name, 'true']:
                washable.append(name.removeprefix('minecraft:'))
            case ['wash', _, 'false']:
                pass
            case ['speed', moisture, around, crowded, speed]:
                growth.append([int(moisture),around=='true',int(crowded),float(speed)])
            case ['sound', name, category, volume, pitch, distance]:
                output['hoe_sound'] = [name,int(category),float(volume),float(pitch),float(distance)]
            case ['horizontal', *names]:
                output['horizontal'] = names
            case ['roots', item]:
                output['roots_item'] = int(item)
            case ['meal_item', item]:
                output['meal_item'] = int(item)
            case ['particles', kind, data]:
                output['meal_event'] = [int(kind), int(data)]
            case _:
                raise ValueError('unexpected native record '+line)
    assert len(seeds)==7 and len(till)==30 and len(support)==63 and len(fruit)==16 and len(bush)==16
    assert len(meals)==sum(count for _,_,_,count in seeds.values())*4
    assert len(growth)==40 and len(washable)==9 and any(row[-1]==10. for row in growth)
    assert len(output)==5 and len(output['horizontal'])==4 and len(hoes)>=6
    tilled = {ground:state for ground,face,blocked,result,state,_ in till if face=='up' and not blocked and result=='Success'}
    assert set(tilled)=={'dirt','grass_block','dirt_path','coarse_dirt'}
    with ZipFile(jar) as archive:
        keys=('grows_crops','supports_crops','supports_nether_wart','supports_pumpkin_stem','supports_melon_stem',
              'supports_pumpkin_stem_fruit','supports_melon_stem_fruit')
        tags={key:expand_tag(archive,'block','minecraft:'+key) for key in keys}
    light={plant:min(value for name,value,_,allowed in support if name==plant and allowed)
           for _,plant,_,_ in seeds.values()}
    # The probe deliberately starts at light 7. An acceptance at that level
    # means this species uses substrate only, unlike CropBlock at light 8.
    light={plant:value for plant,value in light.items() if value>7}
    output.update(minecraft='26.1',protocol=775,jar_sha256=digest(jar),source_sha256=digest(raw),
                  seeds=seeds,hoes=hoes,till=tilled,tags=tags,light=light,washable=washable)
    (project/'mcserver/data/crops.json').write_text(json.dumps(output,indent=2)+'\n',encoding='utf-8')
    fixture=dict(exporter_sha256=digest(exporter),source_sha256=digest(raw),till=till,
                 meal=meals,support=support,fruit=fruit,bush=bush,growth=growth)
    (project/'tests/data/crops_native.json').write_text(json.dumps(fixture,separators=(',',':'))+'\n',encoding='utf-8')
    print(f'Verified {len(seeds)} planting items, {len(hoes)} hoes, {len(meals)} crop uses and {len(fruit)+len(bush)} growth cases.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('minecraft',type=Path)
    parser.add_argument('java',type=Path)
    parser.add_argument('reference',type=Path)
    parser.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1])
    options=parser.parse_args()
    build(options.minecraft.resolve(),options.java.resolve(),options.reference.resolve(),options.project.resolve())
