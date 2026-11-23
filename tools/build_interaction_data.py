"""Compile compact, optional 26.1 property/collision tables. Development tool only."""
import argparse
import hashlib
import json
import struct
from pathlib import Path


def covers_face(boxes, face):
    axis, positive = ((1,False),(1,True),(2,False),(2,True),(0,False),(0,True))[face]
    other = [i for i in range(3) if i != axis]
    rects=[]
    for box in boxes:
        if (positive and box[axis+3] >= 1 and box[axis] < 1) or (not positive and box[axis] <= 0 and box[axis+3] > 0):
            a,b=other
            rect=(max(0,box[a]),max(0,box[b]),min(1,box[a+3]),min(1,box[b+3]))
            if rect[0]<rect[2] and rect[1]<rect[3]:rects.append(rect)
    if not rects:return False
    xs=sorted({0,1,*[r[i] for r in rects for i in (0,2)]})
    zs=sorted({0,1,*[r[i] for r in rects for i in (1,3)]})
    return all(any(r[0]<=x<r[2] and r[1]<=z<r[3] for r in rects)
               for x in ((a+b)/2 for a,b in zip(xs,xs[1:]))
               for z in ((a+b)/2 for a,b in zip(zs,zs[1:])))


def build(source, output):
    blocks=json.loads((source/'blocks.json').read_text(encoding='utf-8'))
    items=json.loads((source/'items.json').read_text(encoding='utf-8'))
    collisions=json.loads((source/'blockCollisionShapes.json').read_text(encoding='utf-8'))
    schemas=[]; schema_ids={}; definitions=[]
    by_state=[0]*(max(b['maxStateId'] for b in blocks)+1)
    shapes=[0]*len(by_state)
    for index,block in enumerate(blocks):
        schema=[]; count=1
        for prop in block['states']:
            values=[True,False] if prop['type']=='bool' else ([int(v) for v in prop['values']] if prop['type']=='int' else prop['values'])
            assert len(values)==prop['num_values']
            count*=len(values);schema.append([prop['name'],values])
        assert count==block['maxStateId']-block['minStateId']+1
        key=json.dumps(schema,separators=(',',':'))
        if key not in schema_ids:
            schema_ids[key]=len(schemas);schemas.append(schema)
        definitions.append([block['name'],block['minStateId'],block['maxStateId'],block['defaultState'],schema_ids[key]])
        shape=collisions['blocks'][block['name']]
        if isinstance(shape,int):shape=[shape]*count
        assert len(shape)==count
        for offset,state in enumerate(range(block['minStateId'],block['maxStateId']+1)):
            by_state[state]=index;shapes[state]=shape[offset]
    shape_count=max(map(int,collisions['shapes']))+1
    offsets=[0];boxes=[];support=bytearray()
    for shape in range(shape_count):
        current=collisions['shapes'][str(shape)]
        boxes.extend(value for box in current for value in box)
        offsets.append(len(boxes))
        support.append(sum(1<<face for face in range(6) if covers_face(current,face)))
    output.mkdir(exist_ok=True,parents=True)
    for name,fmt,values in (('state_blocks','H',by_state),('state_shapes','H',shapes),('shape_offsets','I',offsets),('shape_boxes','f',boxes)):
        (output/(name+'.bin')).write_bytes(struct.pack('<'+fmt*len(values),*values))
    (output/'shape_support.bin').write_bytes(support)
    names=('bucket','water_bucket','lava_bucket','powder_snow_bucket','milk_bucket','pufferfish_bucket','salmon_bucket','cod_bucket','tropical_fish_bucket','axolotl_bucket','tadpole_bucket')
    metadata={'version':'26.1','protocol':775,'schemas':schemas,'blocks':definitions,
              'items':{i['name']:i['id'] for i in items if i['name'] in names},
              'sources':{name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in ('blocks.json','items.json','blockCollisionShapes.json','protocol.json')},
              'source_url':'https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1',
              'wire_reference':{'url':'https://github.com/Minestom/Minestom/blob/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server/network/packet/server/play/MultiBlockChangePacket.java',
                                'sha256':'4991638df528256b6a5a429494b551a898b44b7c8a7d8e11141c2899547d91ed'}}
    (output/'interactions.json').write_text(json.dumps(metadata,separators=(',',':'))+'\n',encoding='utf-8')
    print(len(blocks),'block types,',len(schemas),'shared schemas,',shape_count,'shapes,',len(boxes)//6,'boxes')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source',type=Path);args=parser.parse_args()
    build(args.source,Path(__file__).resolve().parents[1]/'mcserver/data')
