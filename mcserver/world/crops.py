"""Bounded planting and item-use plans backed by the 26.1 crop data."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from ..interaction_data import interaction_data
from ..modules.block_rules import BlockPlan, _Context, relative
from .blocks import AIR_STATES
from .experience import f32


@dataclass(slots=True)
class CropItemPlan(BlockPlan):
    sound: tuple | None = None
    particles: tuple[int, int] | None = None
    drop_face: int | None = None


class CropRules:
    def __init__(self, raw):
        self.data = interaction_data()
        self.hoes = frozenset(map(int, raw['hoes']))
        self.light = raw['light']
        self.meal_item = raw['meal_item']
        self.meal_event = tuple(raw['meal_event'])
        self.hoe_sound = tuple(raw['hoe_sound'])
        self.roots_item = raw['roots_item']
        self.till = raw['till']
        self.directions = tuple(raw['horizontal'])
        self.washable = frozenset(raw['washable'])
        tags = {key: frozenset(members) for key, members in raw['tags'].items()}
        self.growth_soil = tags['grows_crops']
        self.soil = {name: tags['supports_crops'] for name in self.light}
        self.soil['nether_wart'] = tags['supports_nether_wart']
        self.stems, self.attached = {}, {}
        for fruit in ('pumpkin', 'melon'):
            stem = fruit + '_stem'
            attached = 'attached_' + stem
            self.soil[stem] = self.soil[attached] = tags['supports_' + stem]
            self.stems[stem] = (fruit, attached, tags['supports_' + stem + '_fruit'])
            self.attached[attached] = (fruit, self.data.by_name[stem].state(age=7))

    def supported(self, read, position, name):
        return self.data.block(read(relative(position, 'down'))).name in self.soil[name]

    def detached_state(self, read, position, name, state):
        fruit, mature = self.attached[name]
        facing = self.data.block(state).properties(state)['facing']
        return mature if self.data.block(read(relative(position, facing))).name != fruit else state

    def same_stem(self, first, second):
        return ((first in self.attached or second in self.attached)
                and first.removeprefix('attached_') == second.removeprefix('attached_'))

    def till_plan(self, rules, instance, position, face):
        ctx = _Context(instance)
        name = self.data.block(ctx.read(position)).name
        if name == 'rooted_dirt':
            state = self.data.by_name['dirt'].default
            drop_face = face
        else:
            state = self.till.get(name)
            if state is None or face == 0 or ctx.read(relative(position, 'up')) not in AIR_STATES:
                return None
            drop_face = None
        ctx.put(position,state)
        return rules.finish(CropItemPlan(ctx,'till',(position,),sound=self.hoe_sound,drop_face=drop_face))

    def meal_plan(self, rules, instance, position, rng, *, light=15):
        ctx = _Context(instance)
        state = ctx.read(position)
        plant = self.data.block(state)
        name = plant.name
        if name == 'firefly_bush':
            directions = list(self.directions)
            for i in range(len(directions)-1,0,-1):
                j = rng.randrange(i+1)
                directions[i],directions[j] = directions[j],directions[i]
            for direction in directions:
                target = relative(position,direction)
                if ctx.inside(target) and ctx.read(target) in AIR_STATES and rules._supported(ctx,target,state):
                    ctx.put(target,state)
                    break
            else:
                return None
        elif name in self.light or name in self.stems:
            age = plant.properties(state)['age']
            maximum = 3 if name=='beetroots' else 7
            if age==maximum:
                return None
            increase = rng.randrange(4)+2
            if name=='beetroots':
                increase //= 3
            age = min(maximum,age+increase)
            ctx.put(position,plant.state(state,age=age))
            if age==7 and light>=9 and name in self.stems:
                self._fruit(ctx,position,name,rng)
        else:
            from .trees import SAPLING_BLOCKS, grow_tree_changes
            if name in SAPLING_BLOCKS:
                props = plant.properties(state)
                if 'stage' in props and props['stage'] == 0:
                    if rng.randrange(100) < 45:
                        ctx.put(position, plant.state(state, stage=1))
                elif rng.randrange(100) < 45:
                    enc = instance.encoder
                    changes = grow_tree_changes(
                        ctx.read, position, name, rng,
                        min_y=enc.min_y, max_y=enc.min_y + enc.height - 1, max_changes=64,
                    )
                    if not changes:
                        return None
                    for cp, cst in changes.items():
                        ctx.put(cp, cst)
                    return rules.finish(CropItemPlan(ctx, 'fertilize', (position,), particles=self.meal_event))
            elif name == 'sweet_berry_bush':
                age = plant.properties(state)['age']
                if age >= 3:
                    return None
                ctx.put(position, plant.state(state, age=age + 1))
            elif name == 'bamboo_sapling':
                above = relative(position, 'up')
                if not ctx.inside(above) or ctx.read(above) not in AIR_STATES:
                    return None
                ctx.put(position, self.data.by_name['bamboo'].state(age=0, leaves='small', stage=0))
                ctx.put(above, self.data.by_name['bamboo'].state(age=0, leaves='small', stage=0))
            elif name == 'bamboo':
                bx, by, bz = position
                top_y = by
                while top_y - by < 16 and self.data.block(ctx.read((bx, top_y + 1, bz))).name == 'bamboo':
                    top_y += 1
                target = (bx, top_y + 1, bz)
                if top_y - by >= 15 or not ctx.inside(target) or ctx.read(target) not in AIR_STATES:
                    return None
                ctx.put(target, self.data.by_name['bamboo'].state(age=1, leaves='large', stage=1))
            elif name in ('cave_vines', 'cave_vines_plant'):
                if plant.properties(state).get('berries'):
                    return None
                ctx.put(position, plant.state(state, berries=True))
            elif name == 'grass_block':
                above = relative(position, 'up')
                if not ctx.inside(above) or ctx.read(above) not in AIR_STATES:
                    return None
                short_grass = self.data.by_name['short_grass'].default
                poppy = self.data.by_name['poppy'].default
                dandelion = self.data.by_name['dandelion'].default
                grass_st = self.data.by_name['grass_block'].default
                placed = False
                for _ in range(16):
                    tx = position[0] + rng.randint(-3, 3)
                    tz = position[2] + rng.randint(-3, 3)
                    for dy in range(-2, 3):
                        gp = (tx, position[1] + dy, tz)
                        ap = (tx, position[1] + dy + 1, tz)
                        if ctx.inside(ap) and ctx.read(gp) == grass_st and ctx.read(ap) in AIR_STATES:
                            roll = rng.randrange(10)
                            ctx.put(ap, poppy if roll == 0 else (dandelion if roll == 1 else short_grass))
                            placed = True
                            break
                if not placed:
                    return None
            elif name == 'moss_block':
                above = relative(position, 'up')
                if not ctx.inside(above) or ctx.read(above) not in AIR_STATES:
                    return None
                moss = self.data.by_name['moss_block'].default
                carpet = self.data.by_name['moss_carpet'].default
                az = self.data.by_name['azalea'].default
                grass_top = frozenset(('grass_block', 'dirt', 'rooted_dirt', 'podzol', 'mycelium', 'stone', 'deepslate', 'andesite', 'diorite', 'granite', 'tuff'))
                placed = False
                for dx in range(-2, 3):
                    for dz in range(-2, 3):
                        if abs(dx) == 2 and abs(dz) == 2:
                            continue
                        for dy in range(-2, 3):
                            gp = (position[0] + dx, position[1] + dy, position[2] + dz)
                            ap = (gp[0], gp[1] + 1, gp[2])
                            if ctx.inside(ap) and self.data.block(ctx.read(gp)).name in grass_top and ctx.read(ap) in AIR_STATES:
                                if rng.randrange(3) != 0:
                                    ctx.put(gp, moss)
                                    r = rng.randrange(6)
                                    if r == 0:
                                        ctx.put(ap, az)
                                    elif r <= 2:
                                        ctx.put(ap, carpet)
                                    placed = True
                                break
                if not placed:
                    return None
            else:
                return None
        return rules.finish(CropItemPlan(ctx,'fertilize',(position,),particles=self.meal_event))

    def growth_speed(self, read, position, name):
        x,y,z = position
        speed = 1.
        for dz in (-1,0,1):
            for dx in (-1,0,1):
                state = read((x+dx,y-1,z+dz))
                soil = self.data.block(state)
                if soil.name in self.growth_soil:
                    contribution = 3. if soil.properties(state).get('moisture',0) else 1.
                    speed += contribution/4 if dx or dz else contribution
        def same(dx,dz):
            return self.data.block(read((x+dx,y,z+dz))).name==name
        if ((same(-1,0) or same(1,0)) and (same(0,-1) or same(0,1))
            or any(same(dx,dz) for dx,dz in ((-1,-1),(-1,1),(1,-1),(1,1)))):
            speed /= 2
        return speed

    def _fruit(self,ctx,position,name,rng):
        speed = self.growth_speed(ctx.read,position,name)
        if rng.randrange(int(f32(25./speed))+1):
            return
        direction = self.directions[rng.randrange(len(self.directions))]
        target = relative(position,direction)
        fruit, attached, soils = self.stems[name]
        if (ctx.inside(target) and ctx.read(target) in AIR_STATES
            and self.data.block(ctx.read(relative(target,'down'))).name in soils):
            ctx.put(target,self.data.by_name[fruit].default)
            ctx.put(position,self.data.by_name[attached].state(facing=direction))


@lru_cache(maxsize=1)
def crop_rules():
    path = Path(__file__).parents[1]/'data/crops.json'
    return CropRules(json.loads(path.read_bytes()))
