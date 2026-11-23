"""Compile target damage exhaustion and fluid ranges; no runtime archive/JSON trees."""
import argparse
import hashlib,json,tarfile
from pathlib import Path


def main():
    parser=argparse.ArgumentParser();parser.add_argument('reference',type=Path)
    parser.add_argument('--output',type=Path,default=Path('mcserver/data/metabolism.json'));args=parser.parse_args()
    root=args.reference;path=root/'survival-reference/26.1-data.tar.gz';exhaustion={}
    native_raw=(root/'food-reference/native-food-evidence.json').read_bytes();native=json.loads(native_raw)
    assert native['minecraft']=='26.1' and native['protocol']==775
    constants=native['constants']
    with tarfile.open(path,'r:gz') as archive:
        for member in archive.getmembers():
            if '/damage_type/' not in member.name or '/tags/' in member.name or not member.name.endswith('.json'):continue
            name=member.name.rsplit('/damage_type/',1)[1][:-5];value=json.load(archive.extractfile(member))
            exhaustion['minecraft:'+name]=value.get('exhaustion',0.)
    raw=(root/'blocks.json').read_bytes();blocks=json.loads(raw)
    fluid_ranges={name:[next(b for b in blocks if b['name']==name)[key] for key in ('minStateId','maxStateId')] for name in ('water','lava')}
    result={'format':1,'version':'26.1','protocol':775,'damage_exhaustion':exhaustion,'fluid_ranges':fluid_ranges,
        'defaults':{'exhaustion_limit':constants['EXHAUSTION_DROP'],'exhaustion_cap':40.,
            'fast_regen_ticks':constants['HEALTH_TICK_COUNT_SATURATED'],'slow_regen_ticks':constants['HEALTH_TICK_COUNT'],
            'starve_ticks':constants['HEALTH_TICK_COUNT'],'regen_cost':constants['EXHAUSTION_HEAL'],
            'attack_cost':constants['EXHAUSTION_ATTACK'],'mining_cost':constants['EXHAUSTION_MINE'],
            'jump_walk_cost':constants['EXHAUSTION_JUMP'],'jump_sprint_cost':constants['EXHAUSTION_SPRINT_JUMP'],
            'sprint_per_meter':constants['EXHAUSTION_SPRINT'],'water_per_meter':constants['EXHAUSTION_SWIM'],
            'hunger_per_second_per_level':.1,'peaceful_food_ticks':native['verified_rules']['peaceful_food_ticks'],
            'peaceful_restore_ticks':native['verified_rules']['peaceful_health_saturation_ticks']},
        'sources':{'native_data':hashlib.sha256(path.read_bytes()).hexdigest(),'blocks':hashlib.sha256(raw).hexdigest(),
            'native_food_evidence':hashlib.sha256(native_raw).hexdigest(),'native_client':native['artifact_sha256']},
        'urls':['https://github.com/misode/mcmeta/tree/26.1-data/data/minecraft/damage_type',
            'https://github.com/PaperMC/Paper/blob/ver/26.1.2/paper-api/src/main/java/org/bukkit/entity/HumanEntity.java',
            'https://github.com/PaperMC/Paper/blob/ver/26.1.2/paper-server/patches/sources/net/minecraft/server/level/ServerPlayer.java.patch',
            'https://github.com/PaperMC/Paper/blob/ver/26.1.2/paper-server/patches/sources/net/minecraft/world/food/FoodData.java.patch']}
    args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(f'{len(exhaustion)} damage exhaustion values; water/lava ranges {fluid_ranges}')


if __name__=='__main__':main()
