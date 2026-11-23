"""Optional default shield use and directional full blocking."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import random

from ..deadlines import DeadlineQueue
from ..events import (InventoryPacketEvent,InventoryChangeEvent,InventoryScreenEvent,PacketReceiveEvent,
    PlayerDeathEvent,PlayerWorldResetEvent,PlayerLeaveEvent,ItemUseStartEvent)
from ..protocol.state import State
from ..protocol.packets.gameplay import UseItem,UseItemOn,PlayerDigging,SelectHotbar,ContainerClick,BlockAck
from ..protocol.packets.vitals import Attack,EntityStatus
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.effects import SetCooldown,NamedSound
from ..world.durability import damage_stack
from ..world.experience import f32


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


class _Block:
    __slots__=('module','use','before','after','disable','committed','damaged')
    def __init__(self,module,use,amount,disable):
        self.module,self.use=module,use
        self.before=use.inventory.state
        damage=math.floor(f32(1+f32(amount))) if amount>=3 else 0
        self.after=(use.item if use.player.game_mode==1 else
                    damage_stack(use.item,damage,module.maximum,module.unbreaking,module.rng))
        self.damaged=self.after!=use.item
        self.disable,self.committed=disable,False
    def valid(self):
        return self.module._valid(self.use) and self.use.inventory.state==self.before
    def commit(self):
        m,u=self.module,self.use
        if self.after!=u.item:
            u.inventory.slots[u.slot]=self.after;u.inventory.bump()
        if self.disable:
            m._cooldowns[u.player]=m.clock()+self.disable/20
        if self.disable or self.after is None:
            m._drop_use(u.player)
            m._schedule(u.player)
        else:u.item=self.after
        self.committed=True
    async def publish(self):
        if not self.committed:return
        m,u=self.module,self.use
        try:
            packets=[NamedSound(m.data['disabled_sound'] if self.disable else m.data['block_sound'],
                                7,u.player.position,1.,.8+ m.rng.random()*.4)]
            if self.after is None:packets.insert(0,EntityStatus(u.player.entity_id,47 if u.hand==0 else 48))
            if self.disable or self.after is None:packets.append(m._flags(u.player))
            if self.disable:await m.vitals._send(u.player,SetCooldown('minecraft:shield',self.disable))
            if m._active:await m.vitals._entity(u.player,tuple(packets))
        finally:
            if m._active and self.damaged and not u.player.connection.closing:
                await m.inventory.refresh_inventory(u.player)
                await m.inventory.sync_player_slot(u.player,u.slot)


class ShieldModule:
    def __init__(self,inventory,vitals,*,max_users=1024,auto_tick=True,rng=None):
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.vitals=vitals
        self.clock=vitals.clock
        self.queue=DeadlineQueue(self._tick,capacity=max_users,auto=auto_tick,clock=self.clock)
        self.rng=random.Random() if rng is None else rng
        self._uses={};self._pending={};self._cooldowns={}
        self._active=False;self.server=self._context=None
    def setup(self,context):
        inv=self.inventory._context
        if (self._active or not self.queue.active or inv is None or inv._closed or
            inv.server is not context.server or not self.vitals._active or self.vitals.server is not context.server):
            raise ValueError('install matching inventory and vitals first')
        if getattr(self.vitals,'_blocking_service',None) is not None:raise ValueError('blocking service already installed')
        self.data=json.loads((Path(__file__).parents[1]/'data/shield.json').read_text(encoding='utf-8'))
        self.shield=self.inventory.data.item_id('shield')
        self.maximum=self.inventory.data.item_info(self.shield)[0]
        self.unbreaking=context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        self.vitals._blocking_service=self
        self._context,self.server,self._active=context,context.server,True
        context.add_async_cleanup(self.close);context.add_cleanup(self._clear)
        context.add_cleanup(inv.add_async_cleanup(context.aclose))
        context.add_cleanup(self.vitals._context.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent,self.on_packet,priority=-30)
        context.on(PacketReceiveEvent,self.on_input,priority=-75)
        context.on(InventoryChangeEvent,self.on_inventory)
        context.on(InventoryScreenEvent,lambda e:self.stop(e.player),priority=-100)
        for kind in (PlayerDeathEvent,PlayerWorldResetEvent):
            context.on(kind,self.on_reset,priority=-110)
        context.on(PlayerLeaveEvent,self.on_leave,priority=-110)
    def _clear(self):
        if getattr(self.vitals,'_blocking_service',None) is self:del self.vitals._blocking_service
        self._active=False;self.server=None
    def _live(self,p):
        return self._active and self.vitals.can_act(p) and p.can_interact and p.game_mode in (0,1,2)
    def _valid(self,u):
        inv=self.inventory.inventories.get(u.player)
        return (self._live(u.player) and self._uses.get(u.player) is u and inv is u.inventory and
                u.player.instance is u.instance and self.inventory.menu_token(u.player) is None and
                inv.slots[u.slot]==u.item and (u.hand==1 or u.slot==36+inv.selected) and
                self.clock()<u.until)
    def _flags(self,p,hand=None):
        if hand is None:hand=self.inventory.item_use_hand(p)
        return EntityMetadata(p.entity_id,((8,0,0 if hand is None else 1|(2 if hand else 0)),))
    def entity_packets(self,p):
        use=self._uses.get(p)
        return (self._flags(p,use.hand),) if use is not None and self._valid(use) else ()
    def _drop_use(self,p):
        use=self._uses.pop(p,None)
        self.inventory.release_use(p,self)
        return use
    def _schedule(self,p):
        u=self._uses.get(p)
        until=u.until if u is not None else self._cooldowns.get(p)
        if until is None:self.queue.discard(p)
        else:self.queue.set(p,until)
    async def begin(self,p,hand):
        if hand not in (0,1) or not self._live(p) or p in self._pending or self.inventory.menu_token(p) is not None:return False
        old=self._uses.get(p)
        if old is not None and self._valid(old) and old.hand==hand:return True
        inv=self.inventory.inventories.get(p)
        if inv is None or self._cooldowns.get(p,0)>self.clock():return False
        slot=45 if hand else 36+inv.selected
        item=inv.slots[slot]
        if item is None or item.item_id!=self.shield:return False
        try:lease=self.queue.reserve(p)
        except MemoryError:return False
        token=object();self._pending[p]=token
        try:
            event=ItemUseStartEvent(p,hand,item,self.data['duration_ticks'])
            if self.server.events.has(ItemUseStartEvent):await self.server.events.emit(event)
            if event.cancelled:return False
            if (event.hand,event.item,event.duration_ticks)!=(hand,item,self.data['duration_ticks']):
                raise ValueError('shield use hook may cancel but must retain native duration and source')
            if not await self.inventory.acquire_use(p,self,self.stop,hand):return False
            if (not self._live(p) or self._pending.get(p) is not token or
                self.inventory.inventories.get(p) is not inv or inv.slots[slot]!=item or
                (not hand and slot!=36+inv.selected) or self.inventory.menu_token(p) is not None):return False
            now=self.clock()
            use=_Use(p,inv,p.instance,slot,hand,item,now,now+self.data['duration_ticks']/20)
            self._uses[p]=use
            self.inventory.update_use_hand(p,self,hand)
            lease.commit(use.until)
            await self.vitals._entity(p,(self._flags(p,hand),))
            return self._valid(use)
        finally:
            if self._pending.get(p) is token:self._pending.pop(p,None)
            lease.abort()
            if p not in self._uses:self.inventory.release_use(p,self)
    async def stop(self,p):
        self._pending.pop(p,None)
        use=self._drop_use(p);self._schedule(p)
        if use is not None and not p.connection.closing:
            await self.vitals._entity(p,(self._flags(p),))
        return use is not None
    def prepare(self,p,amount,kind,attacker,direct,position):
        u=self._uses.get(p)
        if u is None or not self._valid(u) or self.clock()<u.started+self.data['delay_ticks']/20:return None
        if kind in self.data['bypass']:return None
        source=position if position is not None else (direct or attacker).position if (direct or attacker) is not None else None
        if source is None:return None
        dx,dz=source[0]-p.position[0],source[2]-p.position[2]
        length=math.hypot(dx,dz)
        # Native view vector has zero pitch for the horizontal test. At the
        # exact same X/Z its zero-normalized source vector gives angle pi/2.
        yaw=math.radians(p.rotation[0])
        dot=0. if length<1e-4 else (-math.sin(yaw)*dx+math.cos(yaw)*dz)/length
        if math.acos(max(-1.,min(1.,dot)))>f32(f32(math.pi/180)*self.data['angle_degrees']):return None
        disable=0
        if attacker is not None and kind not in self.data['projectiles']:
            inv=self.inventory.inventories.get(attacker)
            hand=inv.held if inv is not None else None
            seconds=self.data['disable_items'].get(str(hand.item_id),0) if hand is not None else 0
            disable=math.floor(f32(f32(seconds*self.data['disable_scale'])*20)+.5)
        return _Block(self,u,f32(amount),disable)
    async def _tick(self,p):
        if p in self._uses:await self.stop(p)
        if self._cooldowns.get(p,math.inf)<=self.clock():
            self._cooldowns.pop(p,None)
            if self._active:await self.vitals._send(p,SetCooldown('minecraft:shield',0))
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
            try:await self.stop(p)
            finally:
                if packet.sequence>=0:await self.vitals._send(p,BlockAck(packet.sequence))
            return
        if not isinstance(packet,UseItem):return
        inv=self.inventory.inventories.get(p)
        if inv is None or packet.hand not in (0,1):return
        item=inv.slots[45 if packet.hand else 36+inv.selected]
        if item is None or item.item_id!=self.shield:return
        event.handled=True
        try:
            if packet.sequence>=0 and all(math.isfinite(x) for x in (packet.yaw,packet.pitch)) and -90<=packet.pitch<=90:
                if not await self.begin(p,packet.hand):
                    current=self._uses.get(p)
                    await self.vitals._entity(p,(self._flags(p,current.hand if current is not None else None),))
        finally:
            if packet.sequence>=0:await self.vitals._send(p,BlockAck(packet.sequence))
    def on_leave(self,event):
        p=event.player
        self._pending.pop(p,None);self._drop_use(p);self._cooldowns.pop(p,None);self.queue.discard(p)
    async def on_reset(self,event):
        p=event.player;using=p in self._uses;cool=p in self._cooldowns
        self.on_leave(event)
        if using:await self.vitals._entity(p,(self._flags(p),))
        if cool:await self.vitals._send(p,SetCooldown('minecraft:shield',0))
    async def tick(self):return await self.queue.step()
    async def close(self):
        self._active=False
        players=tuple(set(self._uses)|set(self._pending)|set(self._cooldowns))
        for p in players:
            self._pending.pop(p,None);self._drop_use(p);self.queue.discard(p)
        self._cooldowns.clear()
        await self.queue.close()
        for p in players:
            if not p.connection.closing:
                await self.vitals._entity(p,(self._flags(p),))
                await self.vitals._send(p,SetCooldown('minecraft:shield',0))
