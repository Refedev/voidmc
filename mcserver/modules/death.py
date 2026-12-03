"""Optional native-style death ownership transfer, with bounded deferred loot.

Canonical inventory/XP is consumed once. Full entity pools retain the resulting
world-owned loot in a byte/count bounded queue that materializes in small groups.
Removing this in-memory world service discards its pending world loot, just as
removing the item service discards live entities; disk persistence is separate.
"""
from dataclasses import dataclass
from itertools import islice
import math
import random

from .world_loot import WorldLoot as _Loot, WorldLootDelivery
from ..events import (PlayerDeathEvent,PlayerDeathLootEvent,PlayerRespawnedEvent,PlayerLeaveEvent,ExperienceAwardEvent)
from ..gamerules import world_game_rule
from ..world.death import death_data,reward,scatter
from ..world.experience import split


@dataclass(slots=True)
class _Receipt:
    state:object
    instance:object
    dirty:bool=False


class PlayerDeathModule(WorldLootDelivery):
    def __init__(self,vitals,items,*,experience=None,keep_inventory=False,max_pending=64,
                 max_pending_bytes=1048576,max_players=1024,batch_size=16,retry_interval=.25,auto_tick=True,clock=None,rng=None):
        if type(max_players) is not int or not 1 <= max_players <= 4096:raise ValueError('invalid max_players')
        super().__init__(items,experience,max_pending=max_pending,max_pending_bytes=max_pending_bytes,
                         batch_size=batch_size,retry_interval=retry_interval,auto_tick=auto_tick,
                         clock=items.clock if clock is None else clock)
        if type(keep_inventory) is not bool and not callable(keep_inventory):raise TypeError('keep_inventory must be bool or pure callback')
        self.vitals=vitals;self.inventory=items.inventory
        self.keep_inventory,self.max_players=keep_inventory,max_players
        self.rng=rng if rng is not None else random.Random()
        self.server=self._context=self.data=None
        self._handled={};self._preparing={};self._publishing=set()
        self.capacity_fallbacks=self.stale_plans=0

    def setup(self,context):
        if self._active or not self.queue.active:raise ValueError('create a new death service after close')
        if not self.vitals._active or self.vitals.server is not context.server:raise ValueError('install matching vitals first')
        if not self.items._active or self.items.server is not context.server:raise ValueError('install matching items first')
        if self.experience is not None and (not self.experience._active or self.experience.server is not context.server or self.experience.vitals is not self.vitals):
            raise ValueError('install matching experience provider first')
        if getattr(self.vitals,'_death_loot',None) is not None:raise ValueError('death policy already installed')
        self.server,self._context,self._active=context.server,context,True;self._epoch+=1
        self.data=death_data();self._vanishing=context.server.registries.index_of('minecraft:enchantment','minecraft:vanishing_curse')
        self.vitals._death_loot=self;context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        for provider in (self.vitals._context,self.items._context):context.add_cleanup(provider.add_async_cleanup(context.aclose))
        if self.experience is not None:context.add_cleanup(self.experience._context.add_async_cleanup(context.aclose))
        context.on(PlayerDeathEvent,self.on_death,priority=-200)
        context.on(PlayerDeathEvent,lambda event:self.refresh(event.player),priority=200)
        context.on(PlayerRespawnedEvent,self.on_respawned,priority=20)
        context.on(PlayerLeaveEvent,lambda event:self._forget(event.player))

    def _clear(self):
        if getattr(self.vitals,'_death_loot',None) is self:del self.vitals._death_loot
        self.server=None;self._handled.clear();self._preparing.clear();self._publishing.clear()

    def _forget(self,player):
        self._handled.pop(player,None)
        if not self._handled:self._handled.clear()

    def _valid_source(self,player,state,source,token,epoch):
        return (self._active and self._epoch==epoch and self.vitals.get(player) is state and state.dead and
                not player.connection.closing and source.valid() and not self._keep(player) and
                (state.revision,state.progress,state.level,state.experience,player.instance,player.position,player.movement_epoch,player.game_mode)==token)

    def _keep(self,player):
        value=self.keep_inventory(player) if callable(self.keep_inventory) else self.keep_inventory
        if type(value) is not bool:raise ValueError('keep_inventory callback must return bool')
        return world_game_rule(player.instance, 'keep_inventory', value)

    def _stacks(self,values):
        values=tuple(islice(values, 129))
        if len(values)>128 or any(item is None or not self.inventory.data.valid_item(item) for item in values):
            raise ValueError('invalid death loot stacks')
        return values

    def _origin(self,player,inventory):
        mode='crouching' if inventory.sneaking and not inventory.flying else 'standing'
        motion=getattr(self.server,'_player_motion',None)
        state=motion._states.get(player) if motion is not None else None
        if state is not None:mode=state.pose
        x,y,z=player.position
        eye_height = self.data['eye_heights'].get(mode, self.data['eye_heights']['standing'])
        # Movement and entity replication accept coordinates strictly below 30M.
        return x, min(y + eye_height - self.data['eye_offset'], math.nextafter(3e7, 0.)), z

    def _specs(self,stacks,position):return tuple((item,position,scatter(self.rng)) for item in stacks)

    def _reserve(self,record):
        items=xp=None
        try:
            if record.specs:
                items=self.items.reserve(record.instance,record.specs,
                    pickup_delay=self.data['pickup_delay_ticks']/20,allow_outside_height=True)
                items.prepare()
            if record.values and self.experience is not None:
                xp=self.experience.reserve(record.instance,record.values,record.position,allow_outside_height=True)
            if (items is not None and not items.valid()) or (xp is not None and not xp.valid()):raise MemoryError('loot reservation became stale')
            return items,xp
        except BaseException:
            if items is not None:items.abort()
            if xp is not None:xp.abort()
            raise

    async def on_death(self,event):
        player=event.player;state=self.vitals.get(player)
        if (not self._active or state is None or not state.dead or player.connection.closing or
            player in self._preparing or (player in self._handled and self._handled[player].state is state)):return
        if player not in self.inventory.inventories:
            return
        self.inventory.retain_returns(player)
        if len(self._handled)+len(self._preparing)>=self.max_players:self.capacity_fallbacks+=1;return
        keep=self._keep(player)
        if keep or player.game_mode==3:
            self._handled[player]=_Receipt(state,player.instance);return
        epoch=self._epoch
        try:source=self.inventory.prepare_clear(player)
        except MemoryError:self.capacity_fallbacks+=1;return
        token=(state.revision,state.progress,state.level,state.experience,player.instance,player.position,player.movement_epoch,player.game_mode)
        stacks=tuple(item for item in source.items if not any(k==self._vanishing and level>0 for k,level in item.enchantments))
        points=reward(state.level);record=_Loot(player.instance,player.position,epoch)
        origin=self._origin(player,source.inventory);record.specs=self._specs(stacks,origin)
        record.values=split(points) if self.experience is not None else ()
        lease=None;items=xp=None;committed=False
        self._preparing[player]=state
        try:
            # Reserve a bounded fallback before cancellable async callbacks.
            if record.specs or record.values or self.server.events.has(PlayerDeathLootEvent):
                lease=self.queue.reserve(record);self._charge(record)
            if self.server.events.has(PlayerDeathLootEvent):
                plan=await self.server.events.emit(PlayerDeathLootEvent(player,stacks,points))
                if not self._valid_source(player,state,source,token,epoch):self.stale_plans+=1;return
                if type(plan.keep_inventory) is not bool:raise ValueError('keep_inventory plan must be bool')
                if plan.cancelled or plan.keep_inventory:
                    self._handled[player]=_Receipt(state,record.instance);return
                final_stacks = self._stacks(plan.stacks)
                if final_stacks != stacks:
                    record.specs = self._specs(final_stacks, origin)
                points=plan.experience
                if type(points) is not int or not 0<=points<=0x7fffffff:raise ValueError('invalid death XP award')
            if self.experience is not None and points and self.server.events.has(ExperienceAwardEvent):
                award=await self.server.events.emit(ExperienceAwardEvent(record.instance,record.position,points))
                if not self._valid_source(player,state,source,token,epoch):self.stale_plans+=1;return
                if award.cancelled:
                    self._handled[player] = _Receipt(state, record.instance)
                    return
                if award.instance is not record.instance or award.position!=record.position:raise ValueError('death XP source changed')
                points=award.amount
            record.values=split(points,limit=128) if self.experience is not None else ()
            low=record.instance.encoder.min_y-64
            record.specs=tuple(spec for spec in record.specs if spec[1][1]>=low)
            if record.position[1]<low:record.values=()
            if lease is not None:self._charge(record)
            if not self._valid_source(player,state,source,token,epoch):self.stale_plans+=1;return
            try:items,xp=self._reserve(record)
            except MemoryError:items=xp=None
            deferred=bool(record.specs or record.values) and items is None and xp is None
            if not self._valid_source(player,state,source,token,epoch):self.stale_plans+=1;return
            if deferred:
                if lease is None:raise MemoryError('no deferred loot reservation')
                now=self.clock();record.pickup_at=now+self.data['pickup_delay_ticks']/20
                record.items_expire=now+self.items.lifetime
                record.xp_expire=now+self.experience.lifetime if self.experience is not None else now
                self._pending.add(record);lease.commit(now+self.retry_interval)
            else:
                if items is not None:items.commit()
                if xp is not None:xp.commit()
            source.commit();state.progress=0.;state.level=state.experience=0;state.revision+=1
            self._handled[player]=_Receipt(state,record.instance,True);committed=True
            if not deferred:self._release(record)
        except MemoryError:
            self.capacity_fallbacks+=1
        finally:
            if items is not None:items.abort()
            if xp is not None:xp.abort()
            if lease is not None:lease.abort()
            if not committed:
                self._pending.discard(record);self.queue.discard(record);self._release(record)
            self._preparing.pop(player,None)
            if not self._preparing:self._preparing.clear()

    async def refresh(self,player):
        receipt=self._handled.get(player)
        if not self._active or receipt is None or not receipt.dirty or player in self._publishing:return
        self._publishing.add(player)
        try:
            if not player.connection.closing:
                await self.inventory.refresh_inventory(player)
                if self._active:await self.vitals._experience(player)
            if self._active:await self.items.refresh(instance=receipt.instance)
            if self._active and self.experience is not None:await self.experience._publish()
            receipt.dirty=False
        finally:self._publishing.discard(player)

    async def on_respawned(self,event):
        try:await self.refresh(event.player)
        finally:self._forget(event.player)
