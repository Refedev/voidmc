"""Bounded, synchronous block interaction plans. No tick, network or persistence.

A plan records all states it read. The transport layer can run cancellable events,
then commit the plan with Instance.set_blocks(expected=...) without partial edits.
"""
from collections import deque
from dataclasses import dataclass
import math
import random
from ..world.block_ray import BlockRay
from ..world.chests import is_chest, layout as chest_layout, placement as chest_placement
from ..world.precipitation import SUPPORT, precipitation_data
from ..world.sign_placement import is_sign, plan_sign, supported as sign_supported
from ..protocol.packets.gameplay import ItemStack

FACES=((0,-1,0),(0,1,0),(0,0,-1),(0,0,1),(-1,0,0),(1,0,0))
DIRECTION={'down':0,'up':1,'north':2,'south':3,'west':4,'east':5}
NAMES=tuple(DIRECTION)
OPPOSITE={'down':'up','up':'down','north':'south','south':'north','west':'east','east':'west'}
LEFT={'north':'west','west':'south','south':'east','east':'north'}
_KELP = frozenset(('kelp', 'kelp_plant'))
_SUBMERGED = _KELP | {'seagrass', 'tall_seagrass'}
_REEF_COVERS = frozenset(color + suffix for color in ('tube','brain','bubble','fire','horn')
                         for suffix in ('_coral', '_coral_fan')) | {'sea_pickle'}
DOUBLE_PLANTS=frozenset(('tall_seagrass','sunflower','lilac','tall_grass','large_fern','rose_bush','peony','pitcher_plant'))
SOIL=frozenset(('grass_block','dirt','coarse_dirt','rooted_dirt','podzol','mycelium','moss_block','pale_moss_block','farmland','mud','muddy_mangrove_roots'))
CANE_SOIL=SOIL-{'farmland'}|{'sand','red_sand','suspicious_sand'}
LILY_ICE=frozenset(('ice','frosted_ice'))
SMALL_PLANTS=frozenset(('short_grass','fern','poppy','dandelion','blue_orchid','allium','azure_bluet','red_tulip','orange_tulip','white_tulip','pink_tulip','oxeye_daisy','cornflower','lily_of_the_valley','wither_rose','dead_bush','firefly_bush'))
_NON_CONNECTING=frozenset(('barrier','carved_pumpkin','jack_o_lantern','melon','pumpkin'))
_RAILS=frozenset(('rail','powered_rail','detector_rail','activator_rail'))
_BAMBOO_SOIL=SOIL|frozenset(('bamboo','bamboo_sapling','sand','red_sand','gravel'))
_CACTUS_BASES=frozenset(('cactus','sand','red_sand','suspicious_sand'))


def offset(pos,delta):return tuple(a+b for a,b in zip(pos,delta))

def relative(pos,direction):return offset(pos,FACES[DIRECTION[direction]])

def horizontal(yaw):return ('south','west','north','east')[math.floor(yaw/90+.5)%4]


class PlanRejected(ValueError):pass


@dataclass(slots=True)
class BlockPlan:
    context:object
    cause:str
    intent:tuple
    give_item:int|None=None

    @property
    def changes(self):return self.context.changes
    @property
    def expected(self):return self.context.expected


@dataclass(slots=True)
class BucketEmptyPlan(BlockPlan):
    """An accepted liquid bucket use, including successes without a block edit."""
    sounds: tuple[str, ...] = ()


@dataclass(slots=True, kw_only=True)
class CauldronPlan(BlockPlan):
    product: ItemStack
    sound: tuple


INTERACTION_CONSUMED = object()


class _Context:
    __slots__=('instance','expected','changes')
    def __init__(self,instance):
        self.instance=instance;self.expected={};self.changes={}
    def inside(self,pos):
        x,y,z=pos;e=self.instance.encoder
        return e.min_y<=y<e.min_y+e.height and abs(x)<30000000 and abs(z)<30000000
    def original(self,pos):
        if not self.inside(pos):return 0
        if pos not in self.expected:
            if len(self.expected)>=512:raise PlanRejected('interaction dependency limit reached')
            self.expected[pos]=self.instance.get_block(*pos)
        return self.expected[pos]
    def read(self,pos):return self.changes[pos] if pos in self.changes else self.original(pos)
    def put(self,pos,state):
        if not self.inside(pos):raise PlanRejected('interaction outside world bounds')
        old=self.original(pos)
        if state==old:self.changes.pop(pos,None)
        else:
            if pos not in self.changes and len(self.changes)>=64:raise PlanRejected('interaction change limit reached')
            self.changes[pos]=state


class BlockInteractionRules(BlockRay):
    def __init__(self):
        from ..world.crops import crop_rules

        super().__init__()
        self.water=self.data.by_name['water'].default
        self.lily_item=self.basic.item_id('lily_pad')
        self.crops=crop_rules()
        self.crop_rng=random

    @staticmethod
    def door(block):return block.has('hinge') and block.has('half') and block.name.endswith('_door')
    @staticmethod
    def bed(block):return block.name.endswith('_bed') and block.has('part')
    @staticmethod
    def stairs(block):return block.name.endswith('_stairs') and block.has('shape')
    @staticmethod
    def slab(block):return block.name.endswith('_slab') and block.has('type')
    @staticmethod
    def _is_fence(block):return block.name.endswith('_fence') and not block.name.endswith('_fence_gate')
    @staticmethod
    def _is_pane(block):return block.name=='iron_bars' or block.name.endswith('glass_pane')
    @staticmethod
    def _is_wall(block):return block.name.endswith('_wall')
    @staticmethod
    def _is_rail(block):return block.name in _RAILS

    def _rail_state(self,ctx,pos,block,state):
        def has_rail(p):
            return ctx.inside(p) and self.data.block(ctx.read(p)).name in _RAILS
        conn={}
        up_conn={}
        for d in ('north','south','east','west'):
            side=relative(pos,d)
            up=relative(side,'up')
            down=relative(side,'down')
            u=has_rail(up)
            up_conn[d]=u
            conn[d]=u or has_rail(side) or has_rail(down)
        if up_conn['east']:shape='ascending_east'
        elif up_conn['west']:shape='ascending_west'
        elif up_conn['north']:shape='ascending_north'
        elif up_conn['south']:shape='ascending_south'
        else:
            n,s,e,w=conn['north'],conn['south'],conn['east'],conn['west']
            curvable=block.name=='rail'
            if curvable and s and e and not n and not w:shape='south_east'
            elif curvable and s and w and not n and not e:shape='south_west'
            elif curvable and n and w and not s and not e:shape='north_west'
            elif curvable and n and e and not s and not w:shape='north_east'
            elif (e or w) and not (n or s):shape='east_west'
            elif (n or s) and not (e or w):shape='north_south'
            else:
                cur=block.properties(state)['shape']
                shape=cur if cur in ('north_south','east_west') else 'north_south'
        return block.state(state,shape=shape)

    def _connectable_cube(self,state):
        if not state or not self.data.full_cube(state):return False
        name=self.data.block(state).name
        return name not in _NON_CONNECTING and not name.endswith('_leaves') and not name.endswith('shulker_box')

    def _gate_connects(self,neighbor_state,direction):
        nb=self.data.block(neighbor_state)
        if not nb.name.endswith('_fence_gate'):return False
        return (nb.properties(neighbor_state)['facing'] in ('north','south'))==(direction in ('east','west'))

    def _fence_state(self,ctx,pos,block,state):
        updates={}
        is_nether=block.name=='nether_brick_fence'
        for d in ('north','south','east','west'):
            nstate=ctx.read(relative(pos,d))
            nb=self.data.block(nstate)
            conn=(self._connectable_cube(nstate)
                  or (self._is_fence(nb) and (nb.name=='nether_brick_fence')==is_nether)
                  or self._gate_connects(nstate,d))
            updates[d]=conn
        return block.state(state,**updates)

    def _pane_state(self,ctx,pos,block,state):
        updates={}
        for d in ('north','south','east','west'):
            nstate=ctx.read(relative(pos,d))
            nb=self.data.block(nstate)
            updates[d]=self._connectable_cube(nstate) or self._is_pane(nb) or self._is_wall(nb)
        return block.state(state,**updates)

    def _wall_state(self,ctx,pos,block,state):
        up_state=ctx.read(relative(pos,'up'))
        up_block=self.data.block(up_state)
        up_wall=self._is_wall(up_block)
        up_props=up_block.properties(up_state) if up_wall else None
        up_cube=self.data.full_cube(up_state)
        updates={}
        for d in ('north','south','east','west'):
            nstate=ctx.read(relative(pos,d))
            nb=self.data.block(nstate)
            conn=(self._connectable_cube(nstate) or self._is_wall(nb)
                  or self._is_pane(nb) or self._gate_connects(nstate,d))
            if not conn:
                updates[d]='none'
            elif up_cube or (up_wall and up_props.get(d,'none')!='none'):
                updates[d]='tall'
            else:
                updates[d]='low'
        n,s,e,w=updates['north'],updates['south'],updates['east'],updates['west']
        straight=((n!='none' and s!='none' and e=='none' and w=='none' and n==s)
                  or (e!='none' and w!='none' and n=='none' and s=='none' and e==w))
        updates['up']=not (straight and up_state==0)
        return block.state(state,**updates)

    def source_water(self,state):
        block=self.data.block(state)
        return block.name=='water' and block.properties(state)['level']==0

    def cane_supported(self, read, position):
        soil = relative(position, 'down')
        name = self.data.block(read(soil)).name
        if name == 'sugar_cane':
            return True
        if name not in CANE_SOIL:
            return False
        for direction in FACES[2:]:
            state = read(offset(soil, direction))
            if self.water_fluid(state) or self.data.block(state).name == 'frosted_ice':
                return True
        return False

    def replaceable(self,state):
        block=self.data.block(state)
        if block.name=='snow':return block.properties(state)['layers']==1
        return self.basic.replaceable(state) or block.name=='lava'

    def _partner(self,pos,state):
        block=self.data.block(state);props=block.properties(state)
        if self.door(block) or block.name in DOUBLE_PLANTS:
            return relative(pos,'up' if props['half']=='lower' else 'down')
        if self.bed(block):
            return relative(pos,props['facing'] if props['part']=='foot' else OPPOSITE[props['facing']])
        return None

    def _pair_matches(self,ctx,pos,state):
        block=self.data.block(state);props=block.properties(state);partner=self._partner(pos,state)
        if partner is None:return True
        other=ctx.read(partner)
        if self.data.block(other) is not block:return False
        other_props=block.properties(other)
        part='part' if self.bed(block) else 'half'
        if props[part]==other_props[part]:return False
        return all(other_props[key]==value for key,value in props.items() if key!=part)

    def validate(self,plan):
        return all(self._pair_matches(plan.context,pos,state) for pos,state in tuple(plan.changes.items()))

    def _remove(self,ctx,pos):
        state=ctx.read(pos);block=self.data.block(state);props=block.properties(state)
        partner=self._partner(pos,state)
        ctx.put(pos,self.water if block.name in _SUBMERGED or props.get('waterlogged',False) else 0)
        if block.name in ('piston', 'sticky_piston', 'piston_head'):
            redstone = getattr(getattr(ctx.instance, 'server', None), '_redstone', None)
            if redstone is not None:
                partner = redstone.pistons.connected_part(ctx, pos, state)
                if partner is not None:
                    ctx.put(partner, 0)
                    return partner
        if partner is not None:
            other=ctx.read(partner)
            if self.data.block(other) is block:
                other_props=block.properties(other)
                part='part' if self.bed(block) else 'half'
                if other_props.get(part)!=props.get(part):
                    ctx.put(partner,self.water if block.name in _SUBMERGED or other_props.get('waterlogged',False) else 0)
        return partner

    def _supported(self,ctx,pos,state):
        b=self.data.block(state);p=b.properties(state);name=b.name
        if name=='snow':
            below=ctx.read(relative(pos,'down'))
            return bool(precipitation_data().state_flags(below)&SUPPORT)
        if name in _SUBMERGED:
            if name == 'tall_seagrass':
                if not self._pair_matches(ctx, pos, state):
                    return False
                if p['half'] == 'upper':
                    return True
            below = ctx.read(relative(pos, 'down'))
            support = self.data.block(below).name
            if name in _KELP and support in _KELP:
                return True
            # Both cannot_support_kelp and cannot_support_seagrass contain magma.
            return support != 'magma_block' and self.data.supports(below, 1)
        if name in _REEF_COVERS:
            return self.data.supports(ctx.read(relative(pos, 'down')), 1)
        if name=='lily_pad':
            below=ctx.read(relative(pos,'down'))
            return (self.still_water(below) or self.data.block(below).name in LILY_ICE) and not self.basic.fluid(ctx.read(pos))
        if is_sign(b):
            return sign_supported(ctx.read, pos, self.data, state)
        if name=='sugar_cane':
            return self.cane_supported(ctx.read,pos)
        if name in self.crops.soil:
            return self.crops.supported(ctx.read,pos,name)
        if self.door(b):
            return self._pair_matches(ctx,pos,state) and (p['half']=='upper' or self.data.supports(ctx.read(relative(pos,'down')),1))
        if name in DOUBLE_PLANTS:
            return self._pair_matches(ctx,pos,state) and (p['half']=='upper' or self.data.block(ctx.read(relative(pos,'down'))).name in SOIL)
        if name in SMALL_PLANTS or name.endswith('_sapling'):
            soil=self.data.block(ctx.read(relative(pos,'down'))).name
            return soil in SOIL or (name=='dead_bush' and soil in ('sand','red_sand','terracotta'))
        if name in ('redstone_torch', 'redstone_wall_torch'):
            from ..world.redstone_torches import torch_data
            return torch_data().supported(ctx.read, pos, state)
        if name=='ladder' or 'wall_torch' in name:
            face=DIRECTION[p['facing']]
            return self.data.supports(ctx.read(offset(pos,FACES[face^1])),face)
        if name in ('torch','soul_torch'):
            return self.data.supports(ctx.read(relative(pos,'down')),1)
        if name in ('repeater','comparator'):
            from ..world.redstone_diodes import supports_diode
            return supports_diode(ctx.read(relative(pos,'down')))
        if name in ('lantern','soul_lantern'):
            direction='up' if p.get('hanging') else 'down'
            return self.data.supports(ctx.read(relative(pos,direction)),0 if direction=='up' else 1)
        if name=='lever' or name.endswith('_button'):
            direction='down' if p['face']=='floor' else ('up' if p['face']=='ceiling' else OPPOSITE[p['facing']])
            return self.data.supports(ctx.read(relative(pos,direction)),DIRECTION[OPPOSITE[direction]])
        if name.endswith('_pressure_plate'):
            redstone = getattr(getattr(ctx.instance, 'server', None), '_redstone', None)
            if redstone is not None:
                return redstone.data.supports_plate(ctx.read(relative(pos, 'down')))
        if name=='redstone_wire':
            redstone = getattr(getattr(ctx.instance, 'server', None), '_redstone', None)
            if redstone is not None:
                return bool(redstone.data.dust.traits(ctx.read(relative(pos, 'down'))) & 1)
        if name=='cactus':
            below=self.data.block(ctx.read(relative(pos,'down'))).name
            if below not in _CACTUS_BASES:return False
            for d in FACES[2:]:
                nb=ctx.read(offset(pos,d))
                if any(self.data.boxes(nb)) or self.data.block(nb).name=='lava':return False
            return True
        if name.endswith('_carpet'):
            return ctx.read(relative(pos,'down'))!=0
        if name in _RAILS:
            return self.data.supports(ctx.read(relative(pos,'down')),1)
        if name in ('bamboo','bamboo_sapling'):
            return self.data.block(ctx.read(relative(pos,'down'))).name in _BAMBOO_SOIL
        if name=='soul_fire':
            return self.data.block(ctx.read(relative(pos,'down'))).name in ('soul_sand','soul_soil')
        if name=='fire':
            if self.data.supports(ctx.read(relative(pos,'down')),1):
                return True
            fire_phys=getattr(getattr(ctx.instance,'server',None),'_fire_physics',None)
            for d in (FACES[1],*FACES[2:]):
                nb=ctx.read(offset(pos,d))
                if nb!=0 and (fire_phys.is_flammable_state(nb) if fire_phys is not None and fire_phys._active else any(self.data.boxes(nb))):
                    return True
            return False
        return True

    def _stairs_shape(self,ctx,pos,state):
        block=self.data.block(state);props=block.properties(state);facing=props['facing'];half=props['half']
        def compatible(at):
            value=ctx.read(at);b=self.data.block(value)
            return b.properties(value) if self.stairs(b) else None
        def can_take(direction):
            p=compatible(relative(pos,direction))
            return p is None or p['facing']!=facing or p['half']!=half
        front=compatible(relative(pos,facing))
        if front and front['half']==half and (front['facing'] in ('north','south'))!=(facing in ('north','south')) and can_take(OPPOSITE[front['facing']]):
            return 'outer_left' if front['facing']==LEFT[facing] else 'outer_right'
        back=compatible(relative(pos,OPPOSITE[facing]))
        if back and back['half']==half and (back['facing'] in ('north','south'))!=(facing in ('north','south')) and can_take(back['facing']):
            return 'inner_left' if back['facing']==LEFT[facing] else 'inner_right'
        return 'straight'

    def finish(self,plan):
        """Bounded local support/corner updates, not a world-wide physics tick."""
        ctx=plan.context
        queue=deque();seen={}
        def schedule(pos):
            queue.append(pos)
            queue.extend(offset(pos,d) for d in FACES)
        for pos in tuple(ctx.changes):schedule(pos)
        visits=0
        while queue:
            visits+=1
            if visits>2048:raise PlanRejected('interaction neighbour update limit reached')
            pos=queue.popleft()
            if not ctx.inside(pos):continue
            state=ctx.read(pos)
            if seen.get(pos)==state:continue
            seen[pos]=state
            block=self.data.block(state)
            if block.name=='sugar_cane':
                if plan.cause=='place' and pos in plan.intent and not self.cane_supported(ctx.read,pos):
                    raise PlanRejected('sugar cane has no valid support')
                continue  # Block updates schedule a separate one-tick support check.
            if block.name=='cactus':
                if plan.cause=='place' and pos in plan.intent and not self._supported(ctx,pos,state):
                    raise PlanRejected('cactus has no valid support')
                continue
            if not self._supported(ctx,pos,state):
                before=dict(ctx.changes);self._remove(ctx,pos)
                for changed,value in ctx.changes.items():
                    if before.get(changed)!=value:schedule(changed)
            elif block.name in _KELP:
                above = self.data.block(ctx.read(relative(pos, 'up'))).name
                if (above in _KELP) != (block.name == 'kelp_plant'):
                    kind = 'kelp_plant' if above in _KELP else 'kelp'
                    ctx.put(pos, self.data.by_name[kind].default)
                    schedule(pos)
            elif block.name in self.crops.attached:
                changed=self.crops.detached_state(ctx.read,pos,block.name,state)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif block.name in ('grass_block','podzol','mycelium'):
                changed=precipitation_data().snow_cover(state,ctx.read(relative(pos,'up')))
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif is_chest(block.name):
                if chest_layout(ctx.read, pos, self.data, state) is None:
                    ctx.put(pos, block.state(state, type='single'))
                    schedule(pos)
            elif block.name.endswith('_fence_gate'):
                facing=block.properties(state)['facing']
                wall=any(self.data.block(ctx.read(relative(pos,d))).name.endswith('_wall') for d in (LEFT[facing],OPPOSITE[LEFT[facing]]))
                changed=block.state(state,in_wall=wall)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif self.stairs(block):
                shape=self._stairs_shape(ctx,pos,state)
                changed=block.state(state,shape=shape)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif self._is_fence(block):
                changed=self._fence_state(ctx,pos,block,state)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif self._is_pane(block):
                changed=self._pane_state(ctx,pos,block,state)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif self._is_wall(block):
                changed=self._wall_state(ctx,pos,block,state)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
            elif self._is_rail(block):
                changed=self._rail_state(ctx,pos,block,state)
                if changed!=state:ctx.put(pos,changed);schedule(pos)
        if not self.validate(plan):raise PlanRejected('inconsistent multi-block structure')
        return plan

    def _hinge(self,ctx,pos,block,facing,cursor):
        left=relative(pos,LEFT[facing]);right=relative(pos,OPPOSITE[LEFT[facing]])
        lb=ctx.read(left);rb=ctx.read(right)
        left_door=self.data.block(lb) is block and block.properties(lb)['half']=='lower'
        right_door=self.data.block(rb) is block and block.properties(rb)['half']=='lower'
        score=sum(self.data.full_cube(ctx.read(p)) for p in (right,relative(right,'up')))-sum(self.data.full_cube(ctx.read(p)) for p in (left,relative(left,'up')))
        if (left_door and not right_door) or score>0:return 'right'
        if (right_door and not left_door) or score<0:return 'left'
        dx,_,dz=FACES[DIRECTION[OPPOSITE[LEFT[facing]]]]
        return 'right' if (cursor[0]-.5)*dx+(cursor[2]-.5)*dz>0 else 'left'

    def place(self,instance,clicked,face,cursor,yaw,pitch,state,*,sneaking=False):
        if not 0<=face<6:raise PlanRejected('invalid face')
        ctx=_Context(instance);block=self.data.block(state);old=ctx.read(clicked)
        if block.name=='lily_pad':raise PlanRejected('lily pads require a ray action')
        props=block.properties(state);forward=horizontal(yaw)
        adjacent=offset(clicked,FACES[face])
        if self.slab(block) and self.data.block(old) is block:
            kind=block.properties(old)['type']
            merge=(kind=='bottom' and (face==1 or (face>=2 and cursor[1]>.5))) or (kind=='top' and (face==0 or (face>=2 and cursor[1]<=.5)))
            if merge:
                ctx.put(clicked,block.state(old,type='double',waterlogged=False))
                return self.finish(BlockPlan(ctx,'place',(clicked,)))
        if block.name=='snow' and self.data.block(old) is block and face==1:
            layers=block.properties(old)['layers']
            if layers<8:
                ctx.put(clicked,block.state(old,layers=layers+1))
                return self.finish(BlockPlan(ctx,'place',(clicked,)))
        target=clicked if self.replaceable(old) else adjacent
        if block.name=='snow' and self.data.block(old) is block:target=adjacent
        current=ctx.read(target)
        if self.slab(block) and self.data.block(current) is block and block.properties(current)['type']!='double':
            ctx.put(target,block.state(current,type='double',waterlogged=False))
            return self.finish(BlockPlan(ctx,'place',(target,)))
        if block.name=='snow' and self.data.block(current) is block and face==1:
            layers=block.properties(current)['layers']
            if layers<8:
                ctx.put(target,block.state(current,layers=layers+1))
                return self.finish(BlockPlan(ctx,'place',(target,)))
        if not self.replaceable(current):raise PlanRejected('target is not replaceable')
        if block.name in _SUBMERGED:
            if not self.source_water(current):
                raise PlanRejected('underwater plants need source water')
            if block.name == 'tall_seagrass' and not self.source_water(ctx.read(relative(target, 'up'))):
                raise PlanRejected('both halves need source water')
        if is_chest(block.name):
            placed, partner = chest_placement(ctx.read, target, self.data, state, OPPOSITE[forward], face,
                                              wet=self.source_water(current), sneaking=sneaking)
            ctx.put(target, placed)
            if partner is not None:
                partner_pos, partner_state = partner
                ctx.put(partner_pos, partner_state)
            return self.finish(BlockPlan(ctx, 'place', (target,)))
        if is_sign(block):
            result = plan_sign(ctx.read, target, block, state, self.data, face, yaw, pitch,
                               replace_clicked=target == clicked, wet=self.source_water(current), sneaking=sneaking)
            if result is None:
                raise PlanRejected('sign has no valid support')
            ctx.put(target, result)
            return self.finish(BlockPlan(ctx, 'place', (target,)))
        changes={}
        if 'axis' in props:
            axis=('y','y','z','z','x','x')[face]
            values=next(v for n,v,_ in block.schema if n=='axis')
            changes['axis']=axis if axis in values else ('z' if forward in ('north','south') else 'x')
        if 'facing' in props:
            values=next(v for n,v,_ in block.schema if n=='facing')
            facing=forward if self.stairs(block) or self.door(block) or self.bed(block) or block.name.endswith('_fence_gate') else OPPOSITE[forward]
            if 'up' in values:
                yawr,pitchr=math.radians(yaw),math.radians(pitch)
                look=(-math.sin(yawr)*math.cos(pitchr),-math.sin(pitchr),math.cos(yawr)*math.cos(pitchr))
                axis=max(range(3),key=lambda i:abs(look[i]));towards=(('east' if look[0]>0 else 'west'),('up' if look[1]>0 else 'down'),('south' if look[2]>0 else 'north'))[axis]
                facing=OPPOSITE[towards]
            if block.name=='observer':facing=towards
            if block.name=='hopper':facing='down' if face in (0,1) else NAMES[face^1]
            if block.name=='end_rod' or block.name.endswith('lightning_rod'):facing=NAMES[face]
            if block.name in ('ladder','tripwire_hook') or 'wall_torch' in block.name:
                if face<2:raise PlanRejected('wall attachment requires a horizontal face')
                facing=NAMES[face]
            if block.name.endswith('_trapdoor'):facing=NAMES[face] if face>=2 else OPPOSITE[forward]
            if facing in values:changes['facing']=facing
        if block.name=='crafter' and 'orientation' in props:
            yawr,pitchr=math.radians(yaw),math.radians(pitch)
            look=(-math.sin(yawr)*math.cos(pitchr),-math.sin(pitchr),math.cos(yawr)*math.cos(pitchr))
            axis=max(range(3),key=lambda i:abs(look[i]));towards=(('east' if look[0]>0 else 'west'),('up' if look[1]>0 else 'down'),('south' if look[2]>0 else 'north'))[axis]
            if towards=='up':orient=f"down_{forward}"
            elif towards=='down':orient=f"up_{OPPOSITE[forward]}"
            else:orient=f"{OPPOSITE[towards]}_up"
            changes['orientation']=orient
        if block.name=='bell' and 'attachment' in props:
            if face==1:changes['attachment']='floor';changes['facing']=forward
            elif face==0:changes['attachment']='ceiling';changes['facing']=forward
            else:changes['attachment']='single_wall';changes['facing']=NAMES[face]
        if 'half' in props and props['half'] in ('top','bottom'):
            changes['half']='top' if face==0 or (face>=2 and cursor[1]>.5) else 'bottom'
        if self.slab(block):changes['type']='top' if face==0 or (face>=2 and cursor[1]>.5) else 'bottom'
        if 'face' in props:
            changes['face']='floor' if face==1 else ('ceiling' if face==0 else 'wall')
            if face>=2:changes['facing']=NAMES[face]
            else:changes['facing']=forward
        if 'rotation' in props:changes['rotation']=math.floor((yaw+180)*16/360+.5)%16
        if 'waterlogged' in props:changes['waterlogged']=self.source_water(current)
        if 'persistent' in props:changes['persistent']=True
        if 'hanging' in props:changes['hanging']=face==0
        if block.name in ('torch','soul_torch','redstone_torch'):
            if face==0:raise PlanRejected('torch cannot attach to ceiling')
            if face>=2:
                name='wall_torch' if block.name=='torch' else block.name.replace('_torch','_wall_torch')
                block=self.data.by_name[name];state=block.default;changes={'facing':NAMES[face]}
        if self.door(block):
            changes.update(half='lower',facing=forward,hinge=self._hinge(ctx,target,block,forward,cursor),open=False,powered=False)
        elif block.name in DOUBLE_PLANTS:changes['half']='lower'
        if self.bed(block):changes.update(part='foot',facing=forward,occupied=False)
        state=block.state(state,**changes)
        if block.name == 'redstone_wire':
            redstone = getattr(getattr(instance, 'server', None), '_redstone', None)
            if redstone is not None:
                dust = redstone.data.dust
                state = dust.shape(ctx.read, target, dust.with_power(dust.cross, dust.power(state)))
        ctx.put(target,state)
        intent=(target,)
        partner=self._partner(target,state)
        if partner is not None:
            if not ctx.inside(partner) or not self.replaceable(ctx.read(partner)):raise PlanRejected('second block is obstructed')
            key='part' if self.bed(block) else 'half'
            ctx.put(partner,block.state(state,**{key:'head' if self.bed(block) else 'upper'}))
            intent=(target,partner)
        if not self._supported(ctx,target,state):raise PlanRejected('block has no valid support')
        return self.finish(BlockPlan(ctx,'place',intent))

    def break_block(self,instance,pos):
        ctx=_Context(instance);state=ctx.read(pos);block=self.data.block(state)
        if state==0 or block.name in ('water','lava'):return BlockPlan(ctx,'break',(pos,))
        partner=self._remove(ctx,pos)
        return self.finish(BlockPlan(ctx,'break',(pos,) if partner is None else (pos,partner)))

    def interact(self,instance,pos,yaw,*,item=None,may_build=True):
        ctx=_Context(instance);state=ctx.read(pos);block=self.data.block(state)
        if item is not None and block.name.endswith('cauldron'):
            from ..world.cauldron import cauldron_plan
            return cauldron_plan(self,ctx,pos,state,item)
        props=block.properties(state)
        if (self.door(block) or block.name.endswith('_trapdoor')) and block.name not in ('iron_door','iron_trapdoor'):
            if self.door(block) and not self._pair_matches(ctx,pos,state):return BlockPlan(ctx,'interact',(pos,))
            changed=block.state(state,open=not props['open']);ctx.put(pos,changed)
            partner=self._partner(pos,state)
            if partner is not None:ctx.put(partner,block.state(ctx.read(partner),open=not props['open']))
        elif block.name.endswith('_fence_gate'):
            updates={'open':not props['open']}
            if not props['open'] and props['facing']==OPPOSITE[horizontal(yaw)]:updates['facing']=horizontal(yaw)
            ctx.put(pos,block.state(state,**updates))
        elif block.name=='lever':ctx.put(pos,block.state(state,powered=not props['powered']))
        elif block.name=='repeater' and may_build:
            ctx.put(pos,block.state(state,delay=props['delay']%4+1))
        elif block.name=='comparator' and may_build:
            ctx.put(pos,block.state(state,mode='compare' if props['mode']=='subtract' else 'subtract'))
        elif block.name=='redstone_wire' and may_build:
            redstone = getattr(getattr(instance, 'server', None), '_redstone', None)
            if redstone is None:return None
            toggled = redstone.data.dust.toggle(ctx.read, pos, state)
            if toggled == state:return None
            ctx.put(pos, toggled)
        elif block.name.endswith('_button'):
            redstone=getattr(getattr(instance,'server',None),'_redstone',None)
            if redstone is None or not redstone.press_button(ctx,pos,state):return None
            if not ctx.changes:return INTERACTION_CONSUMED
        else:return None
        return self.finish(BlockPlan(ctx,'interact',(pos,)))


    def lily_pad(self,instance,origin,yaw,pitch,reach,has_chunk):
        if not all(math.isfinite(v) for v in (yaw,pitch)) or not -90<=pitch<=90:return None
        from ..world.experience import f32
        from ..world.item_outline import boxes as outline_boxes
        from ..world.native_math import trig_lookup

        ctx=_Context(instance)
        yaw=f32(f32(yaw)*f32(.017453292))
        pitch=f32(f32(pitch)*f32(.017453292))
        horizontal=trig_lookup(pitch,True)
        direction=(f32(-trig_lookup(yaw)*horizontal),-trig_lookup(pitch),f32(trig_lookup(yaw,True)*horizontal))
        hit=self._ray(ctx,origin,direction,reach,True,has_chunk,outline=outline_boxes,source_only=True)
        if hit is None:return None
        _,pos,face,_=hit
        if not ctx.inside(pos) or not has_chunk(pos[0]//16,pos[2]//16):return None
        target=relative(pos,'up')
        if not self.replaceable(ctx.read(target)):target=offset(target,FACES[face])
        if not ctx.inside(target) or not has_chunk(target[0]//16,target[2]//16):return None
        state=self.data.by_name['lily_pad'].default
        if not self.replaceable(ctx.read(target)) or not self._supported(ctx,target,state):return None
        ctx.put(target,state)
        return self.finish(BlockPlan(ctx,'place',(target,)))

    def is_bucket(self,item_id):
        return item_id in (self.data.items['bucket'],self.data.items['water_bucket'],self.data.items['lava_bucket'],self.data.items['powder_snow_bucket'])

    def bucket(self,instance,origin,yaw,pitch,item_id,reach,has_chunk,*,sneaking=False):
        if not self.is_bucket(item_id) or not all(math.isfinite(v) for v in (yaw,pitch)) or not -90<=pitch<=90:return None
        from ..world.item_outline import boxes as outline_boxes

        ctx=_Context(instance);pickup=item_id==self.data.items['bucket']
        yr,pr=math.radians(yaw),math.radians(pitch)
        direction=(-math.sin(yr)*math.cos(pr),-math.sin(pr),math.cos(yr)*math.cos(pr))
        hit=self._ray(ctx,origin,direction,reach,pickup,has_chunk,outline=outline_boxes)
        if hit is None:return None
        _,pos,face,is_source=hit
        if not has_chunk(pos[0]//16,pos[2]//16):return None
        if pickup:
            if not is_source:return None
            state=ctx.read(pos);block=self.data.block(state);props=block.properties(state)
            if props.get('waterlogged',False):
                ctx.put(pos,block.state(state,waterlogged=False));kind='water'
            elif block.name in ('water','lava','powder_snow'):
                ctx.put(pos,0);kind=block.name
            else:return None
            return self.finish(BlockPlan(ctx,'bucket_fill',(pos,),self.data.items[kind+'_bucket']))
        target=offset(pos,FACES[face])
        if item_id!=self.data.items['powder_snow_bucket']:
            water=item_id==self.data.items['water_bucket']
            plan=self._empty_fluid_bucket(ctx,pos,target,water,sneaking)
            if plan is None:return None
            x,_,z=plan.intent[0]
            return plan if has_chunk(x//16,z//16) else None
        current=ctx.read(target)
        if not ctx.inside(target) or not self.replaceable(current):return None
        ctx.put(target,self.data.by_name['powder_snow'].default)
        return self.finish(BlockPlan(ctx,'bucket_empty',(target,)))

    def _empty_fluid_bucket(self,ctx,pos,target,water,sneaking):
        from ..world.bucket import bucket_data, water_evaporates, WATER_RESULT, WATER_CONTAINER, WATER_SOURCE, WATERLOG, LAVA_ALLOWED

        data=bucket_data()
        if water and not sneaking:
            flags=data.flags(ctx.read(pos))
            if flags & WATER_CONTAINER and flags & WATER_RESULT:target=pos
        if not ctx.inside(target):return None
        old=ctx.read(target)
        flags=data.flags(old)
        result=flags & (WATER_RESULT if water else LAVA_ALLOWED)
        if not result:return None
        if water and water_evaporates(ctx.instance):
            return BucketEmptyPlan(ctx,'bucket_evaporate',(target,),sounds=('evaporate',))

        sounds=('water',) if water else ('lava',)
        if result==WATERLOG:
            override=data.water_overrides.get(old)
            if override is None:
                ctx.put(target,self.data.block(old).state(old,waterlogged=True))
            else:
                state,sound=override
                ctx.put(target,state)
                sounds=(sound,'water')
        elif result in (WATER_SOURCE,LAVA_ALLOWED):
            ctx.put(target,self.water if water else self.lava)
        return self.finish(BucketEmptyPlan(ctx,'bucket_empty',(target,),sounds=sounds))
