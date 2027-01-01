"""Optional authoritative item consumption. Hunger/regen is a separate policy."""
from dataclasses import dataclass
import math
import random
import struct

from ..deadlines import DeadlineQueue
from ..events import (InventoryPacketEvent,InventoryChangeEvent,InventoryScreenEvent,PacketReceiveEvent,
    PlayerLeaveEvent,PlayerDeathEvent,PlayerWorldResetEvent,ItemUseStartEvent,ItemConsumeEvent,PlayerConsumedEvent)
from ..protocol.state import State
from ..protocol.packets.gameplay import (UseItem,UseItemOn,PlayerDigging,SelectHotbar,ContainerClick,BlockAck,ItemStack)
from ..protocol.packets.vitals import Attack,EntityStatus
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.effects import SetCooldown,NamedSound
from ..potions import POTION_CONTENTS, potion_effects
from ..world.food import food_data
from .inventory import copy_inventory,snapshot,prepare_drops


@dataclass(slots=True,eq=False)
class _Use:
    player:object
    inventory:object
    instance:object
    hand:int
    slot:int
    item:object
    food:object
    deadline:float
    busy:bool=False
    cancelled:bool=False


@dataclass(slots=True)
class _Dirty:
    use:object
    batch:object
    lease:object
    published:bool=False


class FoodModule:
    """Use/release/finish + canonical item/remainder/food/effect commit.

    Standard component defaults are compiled bytes. Ominous bottle amplification
    follows its native consumable listener; village/trial triggers are external.
    Both base Water Breathing potions use the status-effect transaction.
    """
    def __init__(self,inventory,vitals,*,effects=None,max_users=1024,auto_tick=True,rng=None):
        if type(max_users) is not int or not 1<=max_users<=4096:raise ValueError('max_users must be 1..4096')
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.vitals,self.effects=vitals,effects
        self.queue=DeadlineQueue(self._tick,capacity=max_users,auto=auto_tick,clock=vitals.clock)
        self.rng=random.Random() if rng is None else rng
        self._uses={};self._pending={};self._dirty={};self._cooldowns={}
        self._active=False;self._epoch=0;self._context=None;self.server=None;self.data=None;self._stew_id=None

    def setup(self,context):
        inventory=self.inventory._context;vitals=self.vitals._context
        if (self._active or inventory is None or inventory._closed or inventory.server is not context.server or
            not self.vitals._active or vitals is None or vitals.server is not context.server):raise ValueError('install inventory and vitality first')
        if self.effects is not None and (not self.effects._active or self.effects.vitals is not self.vitals):raise ValueError('install matching effect policy first')
        if getattr(self.inventory,'_food_service',None) is not None:raise ValueError('inventory already has food policy')
        if not self.queue.active:raise ValueError('create a new closed food policy instance')
        self.data=food_data();self._stew_id=self.inventory.data.item_id('suspicious_stew')
        self._potion_item=self.inventory.data.item_id('potion')
        self.server=context.server;self._context=context;self._active=True;self._epoch+=1;self.inventory._food_service=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(inventory.add_async_cleanup(context.aclose));context.add_cleanup(vitals.add_async_cleanup(context.aclose))
        if self.effects is not None:context.add_cleanup(self.effects._context.add_async_cleanup(context.aclose))
        context.on(PacketReceiveEvent,self.on_input,priority=-70)
        context.on(InventoryPacketEvent,self.on_packet,priority=-25)
        context.on(InventoryChangeEvent,self.on_inventory)
        context.on(InventoryScreenEvent,self.on_screen,priority=-100)
        for kind in (PlayerDeathEvent,PlayerWorldResetEvent):context.on(kind,self.on_reset,priority=-100)
        context.on(PlayerLeaveEvent,self.on_leave,priority=-100)

    def _clear(self):
        if getattr(self.inventory,'_food_service',None) is self:del self.inventory._food_service
        self._active=False;self.server=None

    def _live(self,player):
        return (self._active and self.vitals.can_act(player) and player.can_interact and
                self.inventory.inventories.get(player) is not None and player.game_mode in (0,1,2))

    def _valid(self,use):
        if (use.cancelled or self._uses.get(use.player) is not use or not self._live(use.player) or
            use.player.instance is not use.instance or self.inventory.inventories.get(use.player) is not use.inventory or
            self.inventory.menu_token(use.player) is not None):return False
        item=use.inventory.slots[use.slot]
        return (item is not None and use.item.same_item(item) and
                (use.hand==1 or use.slot==36+use.inventory.selected))

    def _can_eat(self,player,food):
        state=self.vitals.get(player)
        return not food.food or food.always_edible or player.game_mode==1 or state.food<20

    def _decode(self,food,item,*,roll):
        additions=[];removals=[];clear=False;teleport=None;sounds=[];raw=food.effects;pos=0
        while pos<len(raw):
            opcode=raw[pos];pos+=1
            if opcode==1:
                probability,count=struct.unpack_from('>fB',raw,pos);pos+=5
                apply=not roll or self.rng.random()<probability
                for _ in range(count):
                    value=struct.unpack_from('>BBIB',raw,pos);pos+=7
                    if apply:additions.append(value)
            elif opcode==2:
                count=raw[pos];pos+=1;removals.extend(raw[pos:pos+count]);pos+=count
            elif opcode==3:clear=True
            elif opcode==4:teleport=struct.unpack_from('>f',raw,pos)[0];pos+=4
            elif opcode==5:
                count=struct.unpack_from('>H',raw,pos)[0];pos+=2;sounds.append(raw[pos:pos+count].decode('utf-8'));pos+=count
            else:raise ValueError('invalid consume program')
        if item.item_id==self._stew_id:additions.extend((identity,0,duration,6) for identity,duration in item.stew_effects)
        if item.item_id == self._potion_item:
            payload = item._component(POTION_CONTENTS)
            if payload is not None:
                additions.extend(potion_effects(payload))
        if food.flags&8:
            native=self.data.metadata['native_specials']['ominous_bottle']
            additions.append((native['effect_id'],item.ominous_amplifier,native['duration'],native['flags']))
        return additions,removals,clear,teleport,sounds

    def _supported(self,food,item):
        additions,removals,clear,teleport,sounds=self._decode(food,item,roll=False)
        if additions or removals or clear:
            if self.effects is None or not self.effects._active:return False
            if len(additions)>40 or any(entry[2]<-1 for entry in additions):return False
            try:
                for identity,*_ in additions:self.effects._identity(identity)
                for identity in removals:self.effects._identity(identity)
            except ValueError:return False
        return True

    def _flags(self,player,hand=None):
        if hand is None:hand=self.inventory.item_use_hand(player)
        return EntityMetadata(player.entity_id,((8,0,0 if hand is None else 1|(2 if hand else 0)),))

    def entity_packets(self,player):
        """Optional PlayerVisibilityModule extra_packets provider for late viewers."""
        use=self._uses.get(player);packets=(self._flags(player,use.hand),) if use is not None and self._valid(use) else ()
        return packets+(self.effects.packets(player) if self.effects is not None else ())

    async def begin(self,player,hand=0):
        if hand not in (0,1) or not self._live(player) or self.inventory.menu_token(player) is not None:return False
        if player in self._dirty:
            await self.sync(player);return False
        if player in self._pending:return False
        use=self._uses.get(player)
        if use is not None and self._valid(use):
            if use.hand==hand:return True
            if use.hand==0 and hand==1:return False
        try:ticket=self.queue.reserve(player)
        except MemoryError:return False
        token=object();self._pending[player]=(token,ticket)
        try:
            if use is not None:await self.stop(player,cancel_pending=False)
            inv=self.inventory.inventories.get(player)
            if inv is None or not self._live(player):return False
            slot=45 if hand else 36+inv.selected;item=inv.slots[slot]
            food=self.data.get(item.item_id) if item is not None else None
            if food is None or not self._can_eat(player,food) or not self._supported(food,item):return False
            cooldown=self._cooldowns.get(player)
            if cooldown is not None and cooldown[0]==item.item_id and cooldown[1]>self.vitals.clock():return False
            ticks=food.ticks
            if self.server.events.has(ItemUseStartEvent):
                event=await self.server.events.emit(ItemUseStartEvent(player,hand,item,ticks))
                if event.cancelled:return False
                if event.item!=item or event.hand!=hand:raise ValueError('use event may change duration, not source item/hand')
                ticks=event.duration_ticks
            if type(ticks) is not int or not 1<=ticks<=72000:raise ValueError('invalid consume duration')
            if not await self.inventory.acquire_use(player,self,self.stop,hand):return False
            if (not self._live(player) or self._pending.get(player)!=(token,ticket) or self.inventory.menu_token(player) is not None or
                self.inventory.inventories.get(player) is not inv or inv.slots[slot] is None or not item.same_item(inv.slots[slot]) or
                (hand==0 and slot!=36+inv.selected) or not self._can_eat(player,food)):return False
            use=_Use(player,inv,player.instance,hand,slot,item,food,self.vitals.clock()+ticks*.05)
            self._uses[player]=use;self.inventory.update_use_hand(player,self,hand);ticket.commit(use.deadline)
            await self.vitals._entity(player,(self._flags(player,hand),));return self._valid(use)
        finally:
            if self._pending.get(player)==(token,ticket):self._pending.pop(player,None)
            ticket.abort()
            if player not in self._uses:self.inventory.release_use(player,self)

    def _pop_use(self,player):
        use=self._uses.pop(player,None)
        if use is not None:self.inventory.release_use(player,self)
        if not self._uses:self._uses.clear()
        return use

    async def stop(self,player,*,correct=True,cancel_pending=True):
        pending=self._pending.pop(player,None) if cancel_pending else None
        if pending is not None:pending[1].abort()
        use=self._pop_use(player)
        if use is None:
            if pending is not None and not player.connection.closing:await self.vitals._entity(player,(self._flags(player),))
            return pending is not None
        use.cancelled=True;self.queue.discard(player)
        if not player.connection.closing:
            await self.vitals._entity(player,(self._flags(player),))
            if correct:await self.inventory.sync_player_slot(player,use.slot)
        self._schedule_cooldown(player);return True

    def _schedule_cooldown(self,player):
        cooldown=self._cooldowns.get(player)
        if cooldown is not None:
            if cooldown[1]>self.vitals.clock():self.queue.set(player,cooldown[1])
            else:self._cooldowns.pop(player,None)

    async def _finish(self,use):
        if not self._valid(use) or use.busy:return False
        player=use.player;inv=use.inventory;use.busy=True;batch=None;effect=None;lease=None;committed=False;dirty=None
        try:
            source=snapshot(inv);item=inv.slots[use.slot];state=self.vitals.get(player)
            nutrition,saturation=use.food.nutrition,use.food.saturation;before_food=(state.food,state.saturation)
            if self.server.events.has(ItemConsumeEvent):
                event=await self.server.events.emit(ItemConsumeEvent(player,use.hand,item,nutrition,saturation))
                if event.cancelled:return False
                if event.item!=item or event.hand!=use.hand:raise ValueError('consume event source is immutable')
                nutrition,saturation=event.nutrition,event.saturation
            if type(nutrition) is not int or not 0<=nutrition<=20 or not math.isfinite(saturation) or not 0<=saturation<=40:
                raise ValueError('invalid meal nutrition/saturation')
            if not self._valid(use):return False
            plan=copy_inventory(inv)
            if player.game_mode!=1:
                plan.slots[use.slot]=item.with_count(item.count-1) if item.count>1 else None
                if use.food.remainder!=65535:
                    remainder=ItemStack(use.food.remainder)
                    if plan.slots[use.slot] is None:plan.slots[use.slot]=remainder;remainder=None
                    else:remainder=plan._merge(remainder,(*range(36,45),*range(9,36)),self.inventory.data)
                    if remainder is not None:
                        batch=await prepare_drops(player,inv,(remainder,),'consume_remainder')
                        if batch is None:return False
            additions,removals,clear,teleport,sounds=self._decode(use.food,item,roll=True)
            if additions or removals or clear:
                if self.effects is None:return False
                try:
                    effect=await self.effects.prepare(player,additions,remove=removals,clear=clear)
                except MemoryError:
                    # Capacity refusal cancels this meal without poisoning the shared queue.
                    return False
                if effect is None:return False
            if (not self._valid(use) or snapshot(inv)!=source or self.vitals.get(player) is not state or
                (state.food,state.saturation)!=before_food or
                (batch is not None and not batch.valid()) or (effect is not None and not effect.valid())):return False
            lease=self.queue.reserve(player)
            if effect is not None:effect.commit()
            if batch is not None:batch.commit()
            inv.slots[:]=plan.slots;inv.bump()
            state.food=min(20,state.food+nutrition);state.saturation=min(float(state.food),state.saturation+saturation);state.revision+=1
            self._pop_use(player);self.queue.discard(player)
            if use.food.cooldown:self._cooldowns[player]=(item.item_id,self.vitals.clock()+use.food.cooldown*.05)
            dirty=self._dirty[player]=_Dirty(use,batch,lease);lease=None;committed=True
            try:
                if self.server.events.has(PlayerConsumedEvent):await self.server.events.emit(PlayerConsumedEvent(player,use.hand,item))
            finally:
                await self._publish(use,effect,teleport,sounds)
            return True
        finally:
            if batch is not None:batch.abort()
            if effect is not None:effect.abort()
            if lease is not None:lease.abort()
            use.busy=False
            if committed and dirty is not None and batch is not None and not dirty.published:
                await batch.publish();dirty.published=True
            if not committed:await self.stop(player)

    def _can_publish(self,use):
        dirty=self._dirty.get(use.player)
        return not use.cancelled and dirty is not None and dirty.use is use and self._live(use.player) and use.player.instance is use.instance

    async def _publish(self,use,effect,teleport,sounds):
        player=use.player
        if not self._can_publish(use):return
        try:
            if self.inventory.item_use_hand(player) is None:
                await self.vitals._entity(player,(EntityStatus(player.entity_id,9),))
            if not self._can_publish(use):return
            await self.vitals._entity(player,(self._flags(player),))
            if not self._can_publish(use):return
            await self.inventory.refresh_inventory(player)
            if not self._can_publish(use):return
            await self.inventory.sync_player_slot(player,use.slot)
            state=self.vitals.get(player)
            if self._can_publish(use):await self.vitals._health(player,state)
            if effect is not None and self._can_publish(use):await effect.publish()
            if use.food.cooldown and self._can_publish(use):
                await self.vitals._send(player,SetCooldown(self.inventory.data.item_name(use.item.item_id),use.food.cooldown))
            for sound in sounds:
                if self._can_publish(use):await self.vitals._entity(player,(NamedSound(sound,7,player.position),))
            if teleport is not None and self._can_publish(use):
                moved=await self._teleport(player,teleport,guard=lambda:self._can_publish(use))
                if moved and self._can_publish(use):
                    native=self.data.metadata['native_specials']['chorus_fruit']
                    await self.vitals._entity(player,(EntityStatus(player.entity_id,native['status']),NamedSound(native['sound'],7,player.position)))
            dirty=self._dirty.get(player)
            if dirty is not None and dirty.use is use and dirty.batch is not None:
                await dirty.batch.publish();dirty.published=True
            if self._can_publish(use):self._clean_dirty(player,use)
        finally:
            if self._can_publish(use):self.queue.set(player,self.vitals.clock()+.05)

    def _clean_dirty(self,player,use):
        dirty=self._dirty.get(player)
        if dirty is not None and dirty.use is use:self._dirty.pop(player,None);dirty.lease.abort()
        self._schedule_cooldown(player)

    async def sync(self,player):
        dirty=self._dirty.get(player)
        if dirty is None or not self._can_publish(dirty.use):return False
        await self.vitals._entity(player,(self._flags(player),))
        if not self._can_publish(dirty.use):return False
        await self.inventory.refresh_inventory(player)
        if not self._can_publish(dirty.use):return False
        await self.inventory.sync_player_slot(player,dirty.use.slot)
        if not self._can_publish(dirty.use):return False
        await self.vitals.sync(player)
        if not self._can_publish(dirty.use):return False
        if self.effects is not None:await self.effects.sync(player)
        if dirty.batch is not None:await dirty.batch.publish();dirty.published=True
        if self._can_publish(dirty.use):self._clean_dirty(player,dirty.use);return True
        return False

    async def _teleport(self,player,diameter,*,guard=None):
        import asyncio
        from ..world.item_physics import ItemPhysics
        physics=ItemPhysics(.6,1.8);origin=player.position;x,y,z=origin;world=player.instance;e=world.encoder;reads=0
        def current():
            return self._live(player) and player.instance is world and player.position==origin and (guard is None or guard())
        for _ in range(16):
            if not current():return False
            nx=x+(self.rng.random()-.5)*diameter
            ny=min(e.min_y+e.height-1,max(e.min_y,y+(self.rng.random()-.5)*diameter))
            nz=z+(self.rng.random()-.5)*diameter
            if abs(nx)>=29999999 or abs(nz)>=29999999:continue
            bx,bz=math.floor(nx),math.floor(nz)
            if not player.has_chunk(bx//16,bz//16):continue
            for ground in range(math.floor(ny),e.min_y,-1):
                reads+=1
                if reads%64==0:
                    await asyncio.sleep(0)
                    if not current():return False
                if self.inventory.data.solid(world.get_block(bx,ground-1,bz)):
                    body=(nx-.3,ny,nz-.3,nx+.3,ny+1.8,nz+.3);cache={}
                    loaded=all(player.has_chunk(cx,cz) for cx in range(math.floor(body[0])//16,math.floor(body[3]-1e-9)//16+1)
                        for cz in range(math.floor(body[2])//16,math.floor(body[5]-1e-9)//16+1))
                    liquid=any(self.inventory.data.fluid(physics.state(world,px,py,pz,cache))
                        for px in range(math.floor(body[0]),math.ceil(body[3]))
                        for py in range(math.floor(body[1]),math.ceil(body[4]))
                        for pz in range(math.floor(body[2]),math.ceil(body[5])))
                    if loaded and body[4]<=e.min_y+e.height and not liquid and physics.clear(world,body,cache) and current():
                        await player.teleport(nx,ny,nz,*player.rotation);return True
                    break
                ny-=1.
        return False

    async def _tick(self,player):
        if player in self._dirty:await self.sync(player);return
        use=self._uses.get(player)
        if use is not None:
            if not self._valid(use):await self.stop(player)
            elif use.deadline<=self.vitals.clock():await self._finish(use)
            else:self.queue.set(player,use.deadline)
        else:self._schedule_cooldown(player)

    async def on_packet(self,event):
        if event.handled:return
        player,packet=event.player,event.packet
        if isinstance(packet,PlayerDigging) and packet.status==5 and (player in self._uses or player in self._pending):
            event.handled=True
            await self.stop(player)
            if packet.sequence>=0:await self.vitals._send(player,BlockAck(packet.sequence))
            return
        if not isinstance(packet,UseItem):return
        inv=self.inventory.inventories.get(player)
        if inv is None:return
        slot=45 if packet.hand==1 else 36+inv.selected;item=inv.slots[slot]
        if item is None or self.data.get(item.item_id) is None:return
        event.handled=True
        try:
            if packet.sequence<0 or packet.hand not in (0,1) or not all(math.isfinite(v) for v in (packet.yaw,packet.pitch)) or not -90<=packet.pitch<=90:return
            if not await self.begin(player,packet.hand):
                current=self._uses.get(player)
                await self.vitals._entity(player,(self._flags(player,current.hand if current is not None else None),))
                await self.inventory.sync_player_slot(player,slot)
        finally:
            if packet.sequence>=0:await self.vitals._send(player,BlockAck(packet.sequence))

    async def on_input(self,event):
        if event.cancelled or not self._active or event.connection.state is not State.PLAY or not event.connection.play_joined:return
        player=event.connection.play.player;use=self._uses.get(player)
        if use is None:
            if player in self._pending and isinstance(event.packet,(Attack,ContainerClick,UseItemOn,SelectHotbar)):
                await self.stop(player)
            return
        packet=event.packet
        stop=isinstance(packet,(Attack,ContainerClick,UseItemOn))
        if isinstance(packet,SelectHotbar):stop=use.hand==0 and packet.slot!=use.inventory.selected
        if isinstance(packet,PlayerDigging) and packet.status in (0,6):stop=True
        if stop:await self.stop(player)

    async def on_inventory(self,event):
        use=self._uses.get(event.player)
        if use is not None and not self._valid(use):await self.stop(event.player)

    async def on_screen(self,event):await self.stop(event.player)

    def _forget(self,player):
        pending=self._pending.pop(player,None)
        if pending is not None:pending[1].abort()
        dirty=self._dirty.pop(player,None)
        if dirty is not None:dirty.use.cancelled=True;dirty.lease.abort()
        use=self._pop_use(player)
        if use is not None:use.cancelled=True
        self._cooldowns.pop(player,None);self.queue.discard(player)

    async def on_reset(self,event):
        had_use=event.player in self._uses or event.player in self._dirty
        cooldown=self._cooldowns.get(event.player)
        self._forget(event.player)
        if had_use and not event.player.connection.closing:await self.vitals._entity(event.player,(self._flags(event.player),))
        if cooldown is not None and not event.player.connection.closing:
            await self.vitals._send(event.player,SetCooldown(self.inventory.data.item_name(cooldown[0]),0))

    def on_leave(self,event):self._forget(event.player)

    async def close(self):
        self._active=False;self._epoch+=1
        players=tuple(set(self._uses)|set(self._pending)|set(self._dirty)|set(self._cooldowns))
        cooldowns=dict(self._cooldowns)
        for player in players:self._forget(player)
        await self.queue.close()
        async def reset(player):
            if not player.connection.closing:
                await self.vitals._entity(player,(self._flags(player),))
                await self.inventory.refresh_inventory(player)
                if player in cooldowns:await self.vitals._send(player,SetCooldown(self.inventory.data.item_name(cooldowns[player][0]),0))
        import asyncio
        for start in range(0,len(players),16):await asyncio.gather(*(reset(player) for player in players[start:start+16]))
