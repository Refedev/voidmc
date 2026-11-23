"""Opt-in spawn-egg use with bounded proposals and atomic inventory consumption."""
import math
from functools import lru_cache
from pathlib import Path
import random
from struct import Struct

from ..events import InventoryPacketEvent,PlayerSpawnEntityEvent
from ..protocol.packets.gameplay import UseItem,UseItemOn,BlockAck
from ..world.experience import f32
from ..world.native_math import trig_lookup
from ..world.item_outline import boxes as outline_boxes
from .block_rules import BlockInteractionRules,_Context,FACES,PlanRejected
from .entities import living_entity_types,baby_entity_types
from .inventory import snapshot

_EGG=Struct('>HHf?')

@lru_cache(maxsize=1)
def egg_data():
    raw=(Path(__file__).parents[1]/'data/spawn_eggs.bin').read_bytes()
    kinds={v.id:v.name for v in living_entity_types().values()}
    return {item:(kinds[identity],health,peaceful)
            for item,identity,health,peaceful in _EGG.iter_unpack(raw)}


class SpawnEggModule:
    def __init__(self,inventory,entities,*,vitals=None,activate=None,max_pending=64,rng=None):
        if type(max_pending) is not int or not 1<=max_pending<=1024:raise ValueError('invalid pending spawn limit')
        if activate is not None and not callable(activate):raise ValueError('activate must be synchronous')
        self.inventory=getattr(inventory,'inventory_owner',inventory)
        self.entities,self.vitals,self.activate=entities,vitals,activate
        self.max_pending=max_pending
        self.rng=random.Random() if rng is None else rng
        self._pending=set();self._active=False;self.server=None;self._context=None

    def setup(self,context):
        parents=(self.inventory._context,self.entities._context)
        if (self._context is not None or any(p is None or p._closed or p.server is not context.server for p in parents)
            or not self.entities._active):raise ValueError('install matching inventory and living entities first')
        if self.vitals is not None:
            if not self.vitals._active or self.vitals.server is not context.server:raise ValueError('install matching vitality first')
            parents+=self.vitals._context,
        if getattr(self.inventory,'_spawn_eggs',None) is not None:raise ValueError('spawn egg provider already installed')
        self.data=egg_data();self.rules=BlockInteractionRules()
        self._context=context;self.server=context.server;self._active=True
        self.inventory._spawn_eggs=self
        context.add_cleanup(self._clear)
        for parent in parents:context.add_cleanup(parent.add_async_cleanup(context.aclose))
        # Block interfaces and item-use policies run before spawn eggs.
        context.on(InventoryPacketEvent,self.on_packet,priority=-10)

    def _clear(self):
        self._active=False;self._pending.clear()
        if getattr(self.inventory,'_spawn_eggs',None) is self:del self.inventory._spawn_eggs

    def _eye(self,player,inv):
        motion=getattr(self.server,'_player_motion',None)
        state=motion._states.get(player) if motion is not None else None
        pose=state.pose if state is not None else 'crouching' if inv.sneaking else 'standing'
        x,y,z=player.position
        return x,y+f32(.4 if pose=='swimming' else 1.27 if pose=='crouching' else 1.62),z

    def _block_target(self,player,inv,packet,ctx,kind):
        pos=packet.location
        if (packet.border_hit or not 0<=packet.face<6 or not self.inventory.in_view(player,pos)
            or not all(math.isfinite(v) and 0<=v<=1 for v in packet.cursor)):return None
        origin=self._eye(player,inv)
        reach=6. if player.game_mode==1 else 5.5
        if sum(max(pos[i]-origin[i],origin[i]-pos[i]-1,0.)**2 for i in range(3))>=reach*reach:return None
        state=ctx.read(pos)
        block=self.rules.data.block(state)
        if block.name in ('spawner','trial_spawner'):return None
        if not inv.sneaking and self.rules.interact(player.instance,pos,player.rotation[0]) is not None:return None
        target=pos if not any(self.rules.data.boxes(state)) else tuple(a+b for a,b in zip(pos,FACES[packet.face]))
        if not ctx.inside(target) or not player.has_chunk(target[0]//16,target[2]//16):return None
        down=target!=pos and packet.face==1
        # EntityType.getYOffset clips a body initially one block above target
        # against shapes intersecting the target voxel (and the voxel below on UP).
        x,y,z=target;width=f32(kind.width)
        radius=width/2
        low=y-1 if down else y
        delta=-2. if down else -1.
        for by in range(low-1,y+2):
            for bz in range(z-1,z+2):
                for bx in range(x-1,x+2):
                    cell=bx,by,bz
                    for box in self.rules.data.boxes(ctx.read(cell)):
                        lo=tuple(cell[i]+box[i] for i in range(3))
                        hi=tuple(cell[i]+box[i+3] for i in range(3))
                        if (hi[0]<=x or lo[0]>=x+1 or hi[1]<=low or lo[1]>=y+1 or hi[2]<=z or lo[2]>=z+1):continue
                        if (hi[0]>x+.5-radius+1e-7 and lo[0]<x+.5+radius-1e-7
                            and hi[2]>z+.5-radius+1e-7 and lo[2]<z+.5+radius-1e-7
                            and y+1>=hi[1]-1e-7):
                            delta=max(delta,hi[1]-(y+1))
        return x+.5,y+1+delta,z+.5

    def _water_target(self,player,inv,packet,ctx):
        if not all(math.isfinite(v) for v in (packet.yaw,packet.pitch)) or not -90<=packet.pitch<=90:return None
        yaw=f32(f32(packet.yaw)*f32(.017453292))
        pitch=f32(f32(packet.pitch)*f32(.017453292))
        direction=(f32(-trig_lookup(yaw)*trig_lookup(pitch,True)),-trig_lookup(pitch),
                   f32(trig_lookup(yaw,True)*trig_lookup(pitch,True)))
        hit=self.rules._ray(ctx,self._eye(player,inv),direction,5. if player.game_mode==1 else 4.5,
                            True,player.has_chunk,outline=outline_boxes)
        if hit is None:return None
        _,pos,_,source=hit
        block=self.rules.data.block(ctx.read(pos))
        if not source or block.name not in ('water','lava'):return None
        return pos[0]+.5,float(pos[1]),pos[2]+.5

    async def use(self,player,inv,packet,item,*,target=None):
        if (not self._active or player in self._pending or len(self._pending)>=self.max_pending
            or not self.inventory._active_in(player,player.instance) or player.game_mode not in (0,1)
            or self.inventory.menu_token(player) is not None or packet.hand not in (0,1)
            or self.inventory.inventories.get(player) is not inv or item is None or item.item_id not in self.data):return False
        name,health,peaceful=self.data[item.item_id]
        difficulty=self.vitals.difficulty if self.vitals is not None else 2
        if difficulty==0 and not peaceful:return False
        kind=living_entity_types()[name]
        if target is not None:
            if not self.entities.contains(target) or target.dead or target.kind.name!=name or name not in baby_entity_types():return False
            if not baby_entity_types()[name][0].egg_offspring:return False
        world=player.instance;inv_before=snapshot(inv);position_before=player.position
        mode=player.game_mode;epoch=player.movement_epoch
        slot=45 if packet.hand else 36+inv.selected
        if inv.slots[slot]!=item:return False
        ctx=_Context(world)
        revision=target._revision if target is not None else None
        point=(target.position if target is not None else self._block_target(player,inv,packet,ctx,kind)
               if isinstance(packet,UseItemOn) else self._water_target(player,inv,packet,ctx))
        if point is None or not world.encoder.min_y<=point[1]<world.encoder.min_y+world.encoder.height:return False
        proposal=(player,world,name,point,item,packet.hand)
        def valid():
            return (self._active and not self._context._closed and self.entities._active
                    and not self.entities._context._closed and self.inventory._active_in(player,world)
                    and self.inventory.inventories.get(player) is inv and snapshot(inv)==inv_before
                    and player.position==position_before and player.movement_epoch==epoch and player.game_mode==mode
                    and self.inventory.menu_token(player) is None
                    and (self.vitals is None or self.vitals.can_act(player) and self.vitals.difficulty==difficulty)
                    and player.has_chunk(math.floor(point[0])//16,math.floor(point[2])//16)
                    and (target is None or self.entities.visible_to(player,target) and not target.dead
                         and target._revision==revision and target.position==point)
                    and all(world.get_block(*pos)==value for pos,value in ctx.expected.items()))
        self._pending.add(player)
        entity=None
        try:
            if not valid():return False
            if self.server.events.has(PlayerSpawnEntityEvent):
                event=await self.server.events.emit(PlayerSpawnEntityEvent(*proposal,parent=target))
                if event.cancelled or event.parent is not target or (event.player,event.instance,event.kind,event.position,event.item,event.hand)!=proposal:return False
            if not valid():return False
            yaw=f32(self.rng.randrange(1<<24)/(1<<24)*360)
            if yaw>=180:yaw-=360
            try:
                entity=self.entities.create(world,name,point,max_health=health,rotation=(yaw,0.),baby=target is not None)
                variants = getattr(self.entities, '_farm_variants', None)
                if variants is not None:
                    variants.initialize(entity, target)
                age=getattr(self.entities,'_age_service',None)
                if age is not None:age.track(entity)
                if self.activate is not None:self.activate(entity)
            except (MemoryError,ValueError):
                if entity is not None:self.entities._retire(entity)
                return False
            except BaseException:
                if entity is not None:self.entities._retire(entity)
                raise
            if not valid() or not self.entities.contains(entity) or entity.dead:
                self.entities._retire(entity);return False
            if mode!=1:
                inv.slots[slot]=item.with_count(item.count-1) if item.count>1 else None
                inv.bump()
            try:await self.entities.refresh(instance=world)
            finally:
                await self.inventory.refresh_inventory(player)
            return True
        finally:self._pending.discard(player)

    async def on_packet(self,event):
        packet=event.packet
        if event.handled or not isinstance(packet,(UseItemOn,UseItem)) or packet.hand not in (0,1):return
        inv=event.inventory;player=event.player
        if self.inventory.inventories.get(player) is not inv:return
        item=inv.slots[45 if packet.hand else 36+inv.selected]
        if item is None or item.item_id not in self.data:return
        # Let the shared block policy open doors and gates before using the egg.
        if isinstance(packet,UseItemOn) and not inv.sneaking and self.inventory.in_view(player,packet.location):
            try:interaction=self.rules.interact(player.instance,packet.location,player.rotation[0])
            except PlanRejected:interaction=None
            if interaction is not None:return
        event.handled=True
        if packet.sequence<0:return
        try:
            try:await self.use(player,inv,packet,item)
            except PlanRejected:return
        finally:
            if not player.connection.closing:await player.connection.send(BlockAck(packet.sequence))
