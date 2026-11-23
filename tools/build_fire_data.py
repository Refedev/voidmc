"""Compile native 26.1 fire resources and constructor-free math probe output."""
from pathlib import Path
from zipfile import ZipFile
import argparse,hashlib,json,sys
def build(jar,probe):
    root=Path(__file__).resolve().parents[1];digest=hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest==json.loads((root/'mcserver/data/melee.json').read_text())['jar_sha256']
    resources={};hashes={}
    with ZipFile(jar) as z:
        for name in ('enchantment/fire_aspect','enchantment/fire_protection','damage_type/on_fire','tags/damage_type/is_fire'):
            raw=z.read('data/minecraft/'+name+'.json');resources[name]=json.loads(raw);hashes[name]=hashlib.sha256(raw).hexdigest()
        for name in ('Entity','LivingEntity'):
            hashes[name+'.class']=hashlib.sha256(z.read('net/minecraft/world/entity/'+name+'.class')).hexdigest()
        hashes['EnchantmentAttributeEffect.class']=hashlib.sha256(z.read('net/minecraft/world/item/enchantment/effects/EnchantmentAttributeEffect.class')).hexdigest()
        lightable=[]
        for tag in ('campfires','candles','candle_cakes'):
            path='tags/block/'+tag
            raw=z.read('data/minecraft/'+path+'.json')
            hashes[path]=hashlib.sha256(raw).hexdigest()
            values=json.loads(raw)['values']
            assert all(value.startswith('minecraft:') for value in values)
            lightable.extend(value.split(':',1)[1] for value in values)
    rows=[];immune=[];extend=creative=None
    for line in probe.read_text(encoding='utf-8').splitlines():
        if '[STDOUT]: ' not in line:continue
        words=line.split('[STDOUT]: ',1)[1].split()
        if words[0]=='ignite':rows.append([float(words[1]),float(words[2]),int(words[3])])
        elif words[0]=='immune':immune.append(words[1].split(':',1)[1])
        elif words[0]=='extend':extend=int(words[1])
        elif words[0]=='creative':creative=int(words[1])
    assert len(rows)==28 and extend==100 and creative==1 and len(immune)==15
    aspect=resources['enchantment/fire_aspect'];effect,=aspect['effects']['minecraft:post_attack']
    assert effect['effect']['type']=='minecraft:ignite' and effect['requirements']['predicate']['is_direct']
    protection=resources['enchantment/fire_protection'];attribute,=protection['effects']['minecraft:attributes']
    assert attribute['operation']=='add_multiplied_base' and attribute['attribute']=='minecraft:burning_time'
    # Development-only semantic tables. Runtime fire loads only the emitted bytes.
    sys.path.insert(0,str(root))
    from mcserver.game_data import game_data
    from mcserver.interaction_data import interaction_data
    basic=game_data();blocks=interaction_data();fluids=bytearray(len(basic.flags))
    for state in range(len(fluids)):
        if not basic.fluid(state):continue
        block=blocks.block(state);level=int(block.properties(state).get('level',0)) if block.name in ('water','lava') else 0
        fluids[state]=(8 if block.name=='lava' else 0)+(8-(level&7) if level<8 else 8)
    for name in ('interactions.json','state_blocks.bin','block_flags.bin'):
        hashes['compiled/'+name]=hashlib.sha256((root/'mcserver/data'/name).read_bytes()).hexdigest()
    hashes['fire_fluids.bin']=hashlib.sha256(fluids).hexdigest()
    (root/'mcserver/data/fire_fluids.bin').write_bytes(fluids)
    data=dict(version='26.1',protocol=775,jar_sha256=digest,fire_aspect_max=aspect['max_level'],
              fire_aspect=effect['effect']['duration'],fire_protection_max=protection['max_level'],
              fire_protection=attribute['amount'],immune=immune,is_fire=resources['tags/damage_type/is_fire']['values'],fluid_states=len(fluids),
              projectile_lightable=lightable,sources=hashes)
    assert all(not name.startswith('#') for name in data['is_fire'])
    (root/'mcserver/data/fire.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
    source=probe.parent/'FireMathProbe.java';(root/'tools/FireMathProbe.java').write_bytes(source.read_bytes())
    fixture=dict(jar_sha256=digest,probe_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                 output_sha256=hashlib.sha256(probe.read_bytes()).hexdigest(),ignite=rows,extend=extend,creative=creative,
                 scope='Actual Entity.igniteForSeconds / LivingEntity.igniteForTicks and Player invulnerability clamp; controlled burning_time, no world or baseTick execution.')
    (root/'tests/data/fire_native.json').write_text(json.dumps(fixture,indent=2)+'\n',encoding='utf-8')
    print('Compiled28 native ignition rows,15 fire-immune types and',len(fluids),'fluid bytes')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('jar',type=Path);p.add_argument('probe',type=Path);a=p.parse_args();build(a.jar,a.probe)
