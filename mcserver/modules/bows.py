"""Optional ordinary bow use. No idle tick and no client-owned inventory edits."""
from dataclasses import dataclass
import math
import random

from ..deadlines import DeadlineQueue
from ..events import (InventoryPacketEvent,InventoryChangeEvent,InventoryScreenEvent,PacketReceiveEvent,
    PlayerDeathEvent,PlayerWorldResetEvent,PlayerLeaveEvent,ItemUseStartEvent,PlayerShootEvent)
from ..protocol.state import State
from ..protocol.packets.gameplay import UseItem,UseItemOn,PlayerDigging,SelectHotbar,ContainerClick
from ..protocol.packets.vitals import Attack
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.gameplay import BlockAck
from ..world.arrow_physics import bow_data,bow_power,launch_velocity
from ..world.durability import damage_stack
from ..world.experience import f32
from .inventory import snapshot,copy_inventory
from .item_damage import publish_equipment_damage


@dataclass(slots=True)
class _Use:
    player:object
    inventory:object
    instance:object
    slot:int
    hand:int
    item:object
    started:float
    until:float
    busy:bool=False


class BowModule:
    def __init__(self,inventory,vitals,arrows,*,max_users=1024,auto_tick=True,rng=None):
        if type(max_users) is not int or not 1<=max_users<=4096:raise ValueError('max_users must be 1..4096')
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.vitals,self.arrows=vitals,arrows
        self.clock=vitals.clock;self.rng=random.Random() if rng is None else rng
        self.queue=DeadlineQueue(self.stop,capacity=max_users,auto=auto_tick,clock=self.clock)
        self._uses={};self._pending={};self._active=False;self.server=self._context=None
    def setup(self,context):
        parent=self.inventory._context
        if (self._context is not None or not self.queue.active or parent is None or parent._closed or parent.server is not context.server
            or not self.vitals._active or self.vitals.server is not context.server or not self.arrows._active
            or self.arrows.server is not context.server or self.arrows.inventory is not self.inventory or self.arrows.vitals is not self.vitals):
            raise ValueError('install matching inventory, vitals and arrows first')
        if getattr(self.inventory,'_bow_service',None) is not None:raise ValueError('bow provider already installed')
        self.data=bow_data();self.maximum=self.inventory.data.item_info(self.data['bow_item'])[0]
        self.enchantments={name:context.server.registries.index_of('minecraft:enchantment','minecraft:'+name)
                           for name in ('power','punch','infinity','flame','unbreaking')}
        self._context,self.server,self._active=context,context.server,True;self.inventory._bow_service=self
        context.add_async_cleanup(self.close);context.add_cleanup(self._clear)
        for provider in (parent,self.vitals._context,self.arrows._context):context.add_cleanup(provider.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent,self.on_packet,priority=-35)
        context.on(PacketReceiveEvent,self.on_input,priority=-80)
        context.on(InventoryChangeEvent,self.on_inventory)
        context.on(InventoryScreenEvent,lambda e:self.stop(e.player),priority=-100)
        for kind in (PlayerDeathEvent,PlayerWorldResetEvent):context.on(kind,lambda e:self.stop(e.player),priority=-110)
        context.on(PlayerLeaveEvent,self.on_leave,priority=-110)
    def _clear(self):
        self._active=False
        if getattr(self.inventory,'_bow_service',None) is self:del self.inventory._bow_service
    def _live(self,p):return self._active and self.vitals.can_act(p) and p.can_interact and p.game_mode in (0,1,2)
    def _valid(self,u):
        return (self._live(u.player) and self._uses.get(u.player) is u and u.player.instance is u.instance
                and self.inventory.inventories.get(u.player) is u.inventory and self.inventory.menu_token(u.player) is None
                and u.inventory.slots[u.slot]==u.item and (u.hand==1 or u.slot==36+u.inventory.selected) and self.clock()<u.until)
    def _flags(self,p):
        hand=self.inventory.item_use_hand(p)
        return EntityMetadata(p.entity_id,((8,0,0 if hand is None else 1|(2 if hand else 0)),))
    def entity_packets(self,p):
        u=self._uses.get(p)
        return (self._flags(p),) if u is not None and self._valid(u) else ()
    def _ammo(self,inv):
        # Native held priority, then Inventory's hotbar/storage/armor/offhand order.
        for slot in (45,36+inv.selected,*range(36,45),*range(9,36),8,7,6,5):
            item=inv.slots[slot]
            if item is not None and item.item_id in self.data['ammo_items']:return slot,item
        return None,None
    def _profile(self,item):
        entries=item.enchantments
        if not entries:return 2.,0,False,False
        ench=dict(entries);ids=self.enchantments
        flame=ench.get(ids['flame'],0)
        if flame and (flame!=self.data['flame_level'] or self.arrows.fire_service() is None):return None
        power,punch=ench.get(ids['power'],0),ench.get(ids['punch'],0)
        if not 0<=power<=5 or not 0<=punch<=2:return None
        return 2.+(1.+.5*(power-1) if power else 0.),punch,bool(ench.get(ids['infinity'],0)),bool(flame)
    async def begin(self,p,hand):
        if hand not in (0,1) or not self._live(p) or p in self._pending or self.inventory.menu_token(p) is not None:return False
        old=self._uses.get(p)
        if old is not None and self._valid(old) and old.hand==hand:return True
        inv=self.inventory.inventories.get(p)
        if inv is None:return False
        slot=45 if hand else 36+inv.selected;item=inv.slots[slot]
        if item is None or item.item_id!=self.data['bow_item'] or self._profile(item) is None:return False
        _,ammo=self._ammo(inv)
        if (ammo is None and p.game_mode!=1) or (ammo is not None and ammo.item_id!=self.data['arrow_item']):return False
        try:lease=self.queue.reserve(p)
        except MemoryError:return False
        token=object();self._pending[p]=token
        try:
            event=ItemUseStartEvent(p,hand,item,self.data['duration_ticks'])
            if self.server.events.has(ItemUseStartEvent):await self.server.events.emit(event)
            if event.cancelled:return False
            if (event.hand,event.item,event.duration_ticks)!=(hand,item,self.data['duration_ticks']):raise ValueError('bow start hook may cancel but must retain source and duration')
            if not await self.inventory.acquire_use(p,self,self.stop,hand):return False
            if (not self._live(p) or self._pending.get(p) is not token or self.inventory.inventories.get(p) is not inv
                or inv.slots[slot]!=item or (not hand and slot!=36+inv.selected) or self.inventory.menu_token(p) is not None
                or self._profile(item) is None):return False
            now=self.clock();use=_Use(p,inv,p.instance,slot,hand,item,now,now+self.data['duration_ticks']/20)
            self._uses[p]=use;self.inventory.update_use_hand(p,self,hand);lease.commit(use.until)
            await self.vitals._entity(p,(self._flags(p),));return self._valid(use)
        finally:
            if self._pending.get(p) is token:self._pending.pop(p,None)
            lease.abort()
            if p not in self._uses:self.inventory.release_use(p,self)
    def _drop(self,p):
        self._pending.pop(p,None);use=self._uses.pop(p,None)
        self.inventory.release_use(p,self);self.queue.discard(p);return use
    async def stop(self,p):
        use=self._drop(p)
        if use is not None and not p.connection.closing:await self.vitals._entity(p,(self._flags(p),))
        return use is not None
    def _pose(self,p):
        motion=getattr(self.server,'_player_motion',None);state=motion._ensure(p) if motion is not None else None
        pose=state.pose if state is not None else 'standing'
        movement=state.known if state is not None else (0.,0.,0.)
        return p.position,p.rotation,p.on_ground,p.movement_epoch,pose,movement
    async def release(self,p):
        u=self._uses.get(p)
        if u is None or u.busy:return False
        u.busy=True;lease=None;committed=False;after=None;ammo_slot=None
        try:
            if not self._valid(u):return False
            power=bow_power(max(0,int((self.clock()-u.started)*20+1e-8)))
            if power<.1:return False
            inv=u.inventory;before=snapshot(inv);mode=p.game_mode;pose=self._pose(p)
            ammo_slot,ammo=self._ammo(inv);profile=self._profile(u.item)
            if profile is None or (ammo is None and mode!=1) or (ammo is not None and ammo.item_id!=self.data['arrow_item']):return False
            base,punch,infinity,flame=profile;free=mode==1 or infinity
            projectile=self.inventory.item('arrow') if ammo is None else ammo.with_count(1)
            position=(pose[0][0],pose[0][1]+self.data['eye_heights'][pose[4]]-self.data['eye_offset'],pose[0][2])
            velocity=launch_velocity(*pose[1],power,pose[5],pose[2],self.rng)
            try:
                lease=self.arrows.reserve(u.instance,position,velocity,owner=p,stack=projectile,weapon=u.item,
                    base_damage=base,punch=punch,critical=power==1.,pickup='creative_only' if free else 'allowed',flame=flame)
            except (MemoryError,ValueError):return False
            event=PlayerShootEvent(p,u.hand,u.item,projectile,power,velocity)
            if self.server.events.has(PlayerShootEvent):await self.server.events.emit(event)
            if event.cancelled:return False
            if (event.player,event.hand,event.weapon,event.projectile,event.power)!=(p,u.hand,u.item,projectile,power):raise ValueError('shoot hook may change velocity or cancel; retain source and charge')
            velocity=tuple(event.velocity)
            if len(velocity)!=3 or not all(math.isfinite(v) for v in velocity) or sum(v*v for v in velocity)>32**2:raise ValueError('shot velocity exceeds finite 32-block/tick limit')
            if (not self._valid(u) or snapshot(inv)!=before or p.game_mode!=mode or self._pose(p)!=pose or not lease.valid()):return False
            plan=copy_inventory(inv)
            if not free:plan.slots[ammo_slot]=None if ammo.count==1 else ammo.with_count(ammo.count-1)
            after=u.item if mode==1 else damage_stack(u.item,1,self.maximum,self.enchantments['unbreaking'],self.rng)
            plan.slots[u.slot]=after
            spec=list(lease.spec);spec[2]=velocity;lease.spec=tuple(spec)
            # No yield between entity construction and the single inventory commit.
            lease.commit();inv.slots[:]=plan.slots;inv.bump();committed=True;self._drop(p)
            return True
        finally:
            u.busy=False
            if lease is not None:lease.abort()
            if not committed:
                if self._uses.get(p) is u:await self.stop(p)
            else:
                try:
                    await lease.publish()
                finally:
                    try:
                        if not p.connection.closing:await self.vitals._entity(p,(self._flags(p),))
                    finally:
                        try:
                            await publish_equipment_damage(self.inventory,p,((u.slot,after is None,48 if u.hand else 47),))
                            if ammo_slot is not None and self.inventory.menu_token(p) is not None:await self.inventory.sync_player_slot(p,ammo_slot)
                        finally:
                            pitch=f32(f32(1./f32(f32(self.rng.randrange(1<<24)/(1<<24)*f32(.4))+f32(1.2)))+f32(power*.5))
                            await self.arrows._sound(u.instance,position,pitch,'minecraft:entity.arrow.shoot',7)
    async def on_inventory(self,event):
        u=self._uses.get(event.player)
        if u is not None and not self._valid(u):await self.stop(event.player)
    async def on_input(self,event):
        if event.cancelled or not self._active or event.connection.state is not State.PLAY or not event.connection.play_joined:return
        p=event.connection.play.player;u=self._uses.get(p);packet=event.packet
        if u is None and p not in self._pending:return
        stop=isinstance(packet,(Attack,ContainerClick,UseItemOn))
        if isinstance(packet,SelectHotbar):stop=u is None or (u.hand==0 and packet.slot!=u.inventory.selected)
        if isinstance(packet,PlayerDigging) and packet.status in (0,6):stop=True
        if stop:await self.stop(p)
    async def on_packet(self,event):
        if event.handled:return
        p,packet=event.player,event.packet
        if isinstance(packet,PlayerDigging) and packet.status==5 and (p in self._uses or p in self._pending):
            event.handled=True
            try:await self.release(p)
            finally:
                if packet.sequence>=0:await self.vitals._send(p,BlockAck(packet.sequence))
            return
        if not isinstance(packet,UseItem):return
        inv=self.inventory.inventories.get(p)
        if inv is None or packet.hand not in (0,1):return
        item=inv.slots[45 if packet.hand else 36+inv.selected]
        if item is None or item.item_id!=self.data['bow_item']:return
        event.handled=True
        try:
            if packet.sequence>=0 and all(math.isfinite(v) for v in (packet.yaw,packet.pitch)) and -90<=packet.pitch<=90:
                if self._live(p):
                    handler=p._handler;previous=handler._position_snapshot()
                    handler.yaw=packet.yaw%360
                    if handler.yaw>=180:handler.yaw-=360
                    handler.pitch=packet.pitch
                    # UseItem snaps rotation, without reporting known movement.
                    await handler._notify_position(previous,reset_movement=False)
                if not await self.begin(p,packet.hand):await self.vitals._entity(p,(self._flags(p),))
        finally:
            if packet.sequence>=0:await self.vitals._send(p,BlockAck(packet.sequence))
    def on_leave(self,event):self._drop(event.player)
    async def tick(self):return await self.queue.step()
    async def close(self):
        self._active=False
        players=tuple(set(self._uses)|set(self._pending))
        for p in players:self._drop(p)
        await self.queue.close()
        for p in players:
            if not p.connection.closing:await self.vitals._entity(p,(self._flags(p),))
