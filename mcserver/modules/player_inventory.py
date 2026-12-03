"""Opt-in canonical player inventory shared by creative/survival/adventure."""
import math
from dataclasses import dataclass
from ..game_data import game_data
from ..statistics import award_drops
from ..protocol.state import State
from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PacketReceiveEvent,PlayerWorldResetEvent,
    InventoryPacketEvent,InventoryChangeEvent,PlayerEquipmentEvent,PlayerFlightEvent,PlayerGameModeChangedEvent,InventoryScreenEvent)
from ..protocol.packets.play import PlayerAbilities
from ..protocol.packets.gameplay import (ItemStack,ContainerContent,ContainerSlot,ContainerClick,CloseContainer,
    SetCreativeSlot,SelectHotbar,SetHotbar,PickBlock,PickEntity,ClientAbilities,UseItem,UseItemOn,PlayerDigging,PlayerInput,BlockAck,BlockUpdate,
    SetPlayerInventorySlot,EntityInteract)
from .inventory import PlayerInventory,CreativeInventory,copy_inventory,snapshot,prepare_drops
from ..protocol.packets.crafting import CraftRecipeRequest,RecipeBookState,RecipeSeen


@dataclass(slots=True)
class _Screen:
    window:int=0
    owner:object=None


class _RetainedReturns(tuple):
    """Death overflow waits for inventory space even after respawn."""
    __slots__ = ()


class PlayerInventoryModule:
    def __init__(self,*,game_modes=(0,1,2),creative_starter=True):
        if not game_modes or any(type(v) is not int or v not in (0,1,2,3) for v in game_modes):raise ValueError('invalid inventory game modes')
        self.game_modes=frozenset(game_modes);self.creative_starter=creative_starter
        self.inventories={};self.data=None;self._context=None
        self._screens={};self._returns={};self._flushing=set();self._return_unsubscribe=None
        self._owned_sources=()
        self._use_owners={}

    def setup(self,context):
        if getattr(context.server,'_inventory_handles',()):raise ValueError('server already has an inventory provider')
        handles=context.server._inventory_handles=[context]
        def release():
            handles.remove(context)
            if not handles:del context.server._inventory_handles
        context.add_cleanup(release);self._context=context
        self.data=game_data();context.add_cleanup(self.inventories.clear)
        context.add_cleanup(self._screens.clear);context.add_cleanup(self._returns.clear);context.add_cleanup(self._flushing.clear)
        context.add_cleanup(self._unwatch_returns)
        context.add_cleanup(self._use_owners.clear)
        context.on(PlayerJoinEvent,self.join);context.on(PlayerLeaveEvent,self._leave,priority=10)
        context.on(PlayerGameModeChangedEvent,self._on_game_mode)
        context.on(PacketReceiveEvent,self.packet)
        context.on(PlayerWorldResetEvent,lambda e:self.refresh_inventory(e.player),priority=10)

    def _unwatch_returns(self):
        if self._return_unsubscribe is not None:self._return_unsubscribe();self._return_unsubscribe=None

    def _watch_returns(self):
        if self._returns and self._return_unsubscribe is None and not self._context._closed:
            self._return_unsubscribe=self._context.server.events.on(InventoryChangeEvent,lambda e:self.flush_returns(e.player),priority=20)
        elif not self._returns:self._unwatch_returns()

    def _leave(self,event):
        self.inventories.pop(event.player,None);self._screens.pop(event.player,None);self._returns.pop(event.player,None)
        self._watch_returns()

    def _on_game_mode(self,event):
        if event.game_mode in (1,3):return
        inv=self.inventories.get(event.player)
        if inv is not None:inv.flying=False

    def menu_token(self,player):
        screen=self._screens.get(player)
        return (screen.owner,screen.window) if screen is not None and screen.owner is not None else None

    async def open_menu(self,player,owner):
        if not self._active_in(player,player.instance):return None
        screen=self._screens.get(player)
        if screen is None:screen=self._screens[player]=_Screen()
        screen.window=(screen.window%0x7fffffff)+1;screen.owner=owner;window=screen.window
        try:
            events=self._context.server.events
            if events.has(InventoryScreenEvent):await events.emit(InventoryScreenEvent(player,owner,window))
            if self.menu_token(player)!=(owner,window) or not self._active_in(player,player.instance):
                self.release_menu(player,owner,window);return None
            return window
        except BaseException:
            self.release_menu(player,owner,window);raise

    def release_menu(self,player,owner,window):
        if self.menu_token(player)==(owner,window):self._screens[player].owner=None

    def pending_items(self,player):return self._returns.get(player,())

    async def acquire_use(self,player,owner,stop,hand):
        if self._context._closed:return False
        current=self._use_owners.get(player)
        if current is not None:
            if current[0] is owner:return True
            await current[1](player)
            if self._context._closed or player in self._use_owners:return False
        self._use_owners[player]=(owner,stop,hand)
        return True

    def item_use_hand(self,player):
        current=self._use_owners.get(player)
        return current[2] if current is not None else None

    async def stop_item_use(self,player):
        current=self._use_owners.get(player)
        if current is not None:
            await current[1](player)

    def update_use_hand(self,player,owner,hand):
        current=self._use_owners.get(player)
        if current is not None and current[0] is owner:
            self._use_owners[player]=(owner,current[1],hand)

    def release_use(self,player,owner):
        current=self._use_owners.get(player)
        if current is not None and current[0] is owner:
            del self._use_owners[player]
            if not self._use_owners:self._use_owners.clear()

    def retain_returns(self, player):
        pending = self.pending_items(player)
        if pending and not isinstance(pending, _RetainedReturns):
            self._returns[player] = _RetainedReturns(pending)

    def add_owned_source(self,prepare):
        """Optional UI-owned inputs; return a small items/valid()/commit() plan.

        Source commits are synchronous, non-failing ownership transfers. Derived
        previews/results are excluded. The caller registers the removal cleanup.
        """
        if not callable(prepare):raise TypeError('owned source must be callable')
        if len(self._owned_sources)>=16:raise MemoryError('owned UI source limit reached')
        entry=(object(),prepare);self._owned_sources+= (entry,)
        def remove():self._owned_sources=tuple(row for row in self._owned_sources if row is not entry)
        return remove

    def prepare_clear(self,player):
        from .inventory_custody import InventoryClearPlan
        return InventoryClearPlan(self,player)

    def hold_returns(self,player,stacks):
        """Bounded canonical custody for a closed UI when overflow cannot drop."""
        stacks=tuple(stacks)
        if any(item is None or not self.data.valid_item(item) for item in stacks):raise ValueError('invalid pending item')
        before=self._returns.get(player,());after=before+stacks
        if len(after)>16:raise MemoryError('pending inventory return limit reached')
        if stacks:
            self._returns[player] = (_RetainedReturns(after) if isinstance(before, _RetainedReturns)
                                     or not player.can_interact else after)
            self.inventories[player].bump()
            self._watch_returns()

    async def flush_returns(self,player):
        if player in self._flushing:return False
        pending=self._returns.get(player,());inv=self.inventories.get(player)
        if not pending or inv is None or not self._active_in(player,player.instance):return False
        self._flushing.add(player);batch=None
        try:
            before=snapshot(inv);instance=player.instance;plan=copy_inventory(inv);remaining=[]
            for item in pending:
                left=plan._merge(item,range(9,45),self.data)
                if left is not None:remaining.append(left)
            retained = isinstance(pending, _RetainedReturns)
            if remaining and not retained:batch=await prepare_drops(player,inv,remaining,'inventory_return')
            if (not self._active_in(player,instance) or snapshot(inv)!=before or self._returns.get(player) is not pending or
                (batch is not None and not batch.valid())):return False
            if batch is not None:batch.commit();remaining=[]
            if tuple(remaining)==pending and plan.slots==inv.slots:return False
            inv.slots[:]=plan.slots
            if remaining:self._returns[player]=_RetainedReturns(remaining) if retained else tuple(remaining)
            else:self._returns.pop(player,None)
            self._watch_returns()
            inv.bump()
            try:await self.refresh_inventory(player)
            finally:
                if batch is not None:await batch.publish()
            return True
        finally:
            if batch is not None:batch.abort()
            self._flushing.discard(player)

    async def join(self,event):
        player=event.player
        if player.game_mode not in self.game_modes or player in self.inventories:return
        inv=self.inventories[player]=CreativeInventory() if player.game_mode==1 else PlayerInventory()
        if player.game_mode==1 and self.creative_starter:
            for slot,name in enumerate(('stone','grass_block','dirt','oak_log','oak_leaves','sand')):
                inv.slots[36+slot]=ItemStack(self.data.items[name],64)
        await player.connection.send(ContainerContent(inv.state,inv.slots))
        await player.connection.send(SetHotbar(0));await self._notify_changes(player)

    def _active_in(self,player,instance):
        return (self._context is not None and not self._context._closed and player.instance is instance and
                player in self.inventories and player.game_mode in self.game_modes and player.can_interact)

    def in_view(self,player,pos):
        x,y,z=pos;e=player.instance.encoder
        return e.min_y<=y<e.min_y+e.height and abs(x)<30000000 and abs(z)<30000000 and player.has_chunk(x//16,z//16)

    def reachable(self,player,pos):
        x,y,z=player.position;reach=6. if player.game_mode==1 else 4.5
        return self.in_view(player,pos) and (pos[0]+.5-x)**2+(pos[1]+.5-y-1.62)**2+(pos[2]+.5-z)**2<=reach*reach

    async def correct(self,player,pos):
        if self.in_view(player,pos):await player.connection.send(BlockUpdate(pos,player.instance.get_block(*pos)))

    def equipment(self, player):
        """Canonical main/off hand + boots/leggings/chest/helmet for observers."""
        inv = self.inventories.get(player)
        if inv is None:
            return (None,) * 6
        return (inv.held, inv.slots[45], inv.slots[8], inv.slots[7], inv.slots[6], inv.slots[5])


    async def _notify_equipment(self, player):
        events = player.connection.server.events
        if events.has(PlayerEquipmentEvent):
            await events.emit(PlayerEquipmentEvent(player, self.equipment(player)))


    async def refresh_inventory(self,player):
        inv=self.inventories.get(player)
        if inv is None:return
        inv.drag=-1;inv.drag_slots=0
        await player.connection.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
        await self._notify_changes(player)
        if self.menu_token(player) is not None:await self.sync_player_slot(player,45)

    async def sync_player_slot(self,player,slot):
        """Refresh a canonical window-0 slot via native inventory numbering.

        Craft/result slots 0..4 do not belong to this packet. Unlike a menu's
        full content, this packet reaches the hidden offhand in any open UI.
        """
        inv=self.inventories.get(player)
        if inv is None:return False
        if type(slot) is not int:raise ValueError('canonical player slot required')
        if 36<=slot<=44:native=slot-36
        elif 9<=slot<=35:native=slot
        elif 5<=slot<=8:native=44-slot
        elif slot==45:native=40
        else:raise ValueError('slot is not in native player inventory')
        await player.connection.send(SetPlayerInventorySlot(native,inv.slots[slot]));return True


    async def _apply_drop_plan(self,player,inv,plan,stacks,reason):
        before=snapshot(inv);instance=player.instance;mode=player.game_mode
        batch=await prepare_drops(player,inv,stacks,reason)
        if batch is None:return False
        try:
            if not self._active_in(player,instance) or player.game_mode!=mode or snapshot(inv)!=before or not batch.valid():return False
            batch.commit()
            inv.slots[:]=plan.slots;inv.cursor=plan.cursor
            inv.drag,inv.drag_slots=plan.drag,plan.drag_slots;inv.bump()
            award_drops(player,stacks)
            await player.connection.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
            await batch.publish()
            return True
        finally:batch.abort()


    async def return_cursor(self,player,inv,reason):
        before=snapshot(inv);plan=copy_inventory(inv);batch=None
        if plan.cursor is not None:plan.cursor=plan._merge(plan.cursor,range(9,45),self.data)
        if plan.cursor is not None and player.can_interact:
            batch=await prepare_drops(player,inv,(plan.cursor,),reason)
            if batch is not None:plan.cursor=None
        try:
            if (self.inventories.get(player) is not inv or snapshot(inv)!=before or
                    (batch is not None and (not player.can_interact or not batch.valid()))):return False
            if batch is not None:batch.commit()
            inv.slots[:]=plan.slots;inv.cursor=plan.cursor
            inv.drag=-1;inv.drag_slots=0;inv.bump()
            if batch is not None:await batch.publish()
            return True
        finally:
            if batch is not None:batch.abort()


    async def packet(self, event):
        if event.cancelled:
            return
        c = event.connection
        if c.state is not State.PLAY or not c.play_joined:
            return
        player = c.play.player
        inv = self.inventories.get(player)
        if inv is None:
            return
        state, selected = inv.state, inv.selected
        hidden_swap=(self.menu_token(player) is not None and
                     ((isinstance(event.packet,ContainerClick) and event.packet.mode==2 and event.packet.button==40) or
                      (isinstance(event.packet,PlayerDigging) and event.packet.status==6)))
        try:
            await self._packet(event)
        finally:
            if inv.state != state or inv.selected != selected:
                await self._notify_changes(player)
            if hidden_swap:await self.sync_player_slot(player,45)


    async def _notify_changes(self,player):
        inv=self.inventories.get(player)
        if inv is None or (inv.state,inv.selected)==(inv.notified_state,inv.notified_selected):return
        inv.notified_state,inv.notified_selected=inv.state,inv.selected
        await self._notify_equipment(player)
        events=player.connection.server.events
        if events.has(InventoryChangeEvent):await events.emit(InventoryChangeEvent(player,inv))

    def pickup_targets(self,inv,item):
        primary=36+inv.selected
        return (primary,45,*(i for i in range(9,45) if i!=primary)) if item.same_item(inv.slots[45]) else (primary,*(i for i in range(9,45) if i!=primary))

    async def set_item(self,player,slot,item):
        inv=self.inventories.get(player)
        if inv is None:raise ValueError('player has no inventory')
        if type(slot) is not int or not 1<=slot<=45 or not self.data.valid_item(item):raise ValueError('invalid inventory item/slot')
        if item is not None and inv.capacity(slot,item,self.data)<item.count:raise ValueError('item does not fit this slot')
        if inv.slots[slot]==item:return False
        inv.slots[slot]=item;inv.bump();await self.refresh_inventory(player);return True

    def item(self,name,count=1,*,damage=0,block_state=None,enchantments=None,stored_enchantments=None,potion=None):
        """Construct a validated stack by target registry name; names load lazily."""
        if self.data is None:raise RuntimeError('install the inventory provider first')
        item=ItemStack(self.data.item_id(name),count).with_damage(damage)
        if block_state is not None:item=item.with_block_state(block_state)
        if enchantments is not None:item=item.with_enchantments(enchantments)
        if stored_enchantments is not None:item=item.with_stored_enchantments(stored_enchantments)
        if potion is not None:item=item.with_potion(potion)
        if not self.data.valid_item(item):raise ValueError('invalid item stack')
        return item

    async def give(self,player,item):
        if not self.data.valid_item(item) or item is None:raise ValueError('invalid inventory item')
        inv=self.inventories.get(player)
        if inv is None:raise ValueError('player has no inventory')
        remaining=inv._merge(item,self.pickup_targets(inv,item),self.data)
        if remaining!=item:inv.bump();await self.refresh_inventory(player)
        return remaining

    async def _packet(self,event):
        c,p=event.connection,event.packet;player=c.play.player;inv=self.inventories.get(player)
        if inv is None:return
        if isinstance(p,PlayerInput):
            inv.sneaking=bool(p.inputs&32);return
        known=(SetCreativeSlot,SelectHotbar,PlayerDigging,UseItemOn,ContainerClick,CloseContainer,PickBlock,PickEntity,EntityInteract,ClientAbilities,UseItem,
            CraftRecipeRequest,RecipeBookState,RecipeSeen)
        if not isinstance(p,known):return
        events=c.server.events
        instance=player.instance
        if events.has(InventoryPacketEvent):
            request=await events.emit(InventoryPacketEvent(player,inv,p))
            if request.handled:event.cancelled=True;return
        event.cancelled=True
        if not self._active_in(player,player.instance) and not isinstance(p,CloseContainer):
            if isinstance(p,(PlayerDigging,UseItemOn,UseItem)) and p.sequence>=0:await c.send(BlockAck(p.sequence))
            return
        creative=player.game_mode==1
        if isinstance(p,SetCreativeSlot):
            item=p.item
            # Creative's explicit set-slot packet retains its native permissive
            # armor-slot behavior. Ordinary inventory clicks use slot filters.
            if creative and self.data.valid_item(item):
                if p.slot==-1 and item is not None:
                    await self._apply_drop_plan(player,inv,copy_inventory(inv),(item,),'creative_clone')
                elif 1<=p.slot<=45:
                    inv.slots[p.slot]=item;inv.bump();await c.send(ContainerSlot(inv.state,p.slot,item));return
            await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
        elif isinstance(p,SelectHotbar):
            if 0<=p.slot<=8:inv.selected=p.slot
            else:await c.send(SetHotbar(inv.selected))
        elif isinstance(p,ClientAbilities):
            inv.flying=player.game_mode==3 or (creative and bool(p.flags&2))
            player._handler._creative_flying=creative and inv.flying
            flags=(0x0d if creative else 0x05 if player.game_mode==3 else 0)|(2 if inv.flying else 0)
            await c.send(PlayerAbilities(flags))
            if events.has(PlayerFlightEvent):await events.emit(PlayerFlightEvent(player,inv.flying))
        elif isinstance(p,ContainerClick):
            if p.window!=0 or p.state!=inv.state:
                inv.drag=-1;inv.drag_slots=0
                await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
            elif p.mode==4 or (p.mode==0 and p.slot==-999):
                plan=copy_inventory(inv);drops=[]
                plan.click(p.slot,p.button,p.mode,self.data,drops=drops,creative=creative)
                if not drops or not await self._apply_drop_plan(player,inv,plan,drops,'inventory_throw'):
                    inv.drag=-1;inv.drag_slots=0;await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
            elif inv.click(p.slot,p.button,p.mode,self.data,creative=creative):
                await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
        elif isinstance(p,CloseContainer):
            if p.window!=0:return
            await self.return_cursor(player,inv,'inventory_close')
            if self.inventories.get(player) is inv:await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
        elif isinstance(p,(PickBlock,PickEntity)):
            if (player.instance is not instance or self.inventories.get(player) is not inv
                or player.game_mode==3 or self.menu_token(player) is not None):return
            from .pick_item import target_stack,select_stack
            stack=target_stack(self,player,inv,p)
            if stack is None:return
            changed=select_stack(inv,stack,creative)
            await c.send(SetHotbar(inv.selected))
            if changed:await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
        elif isinstance(p,PlayerDigging):
            if p.sequence<0:return
            if p.status==6:
                hot=36+inv.selected;inv.slots[hot],inv.slots[45]=inv.slots[45],inv.slots[hot]
                inv.bump();await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
            elif p.status in (3,4) and inv.held:
                old=inv.held;count=old.count if p.status==3 else 1;plan=copy_inventory(inv)
                plan.slots[36+inv.selected]=old.with_count(old.count-count) if old.count>count else None
                if not await self._apply_drop_plan(player,inv,plan,(old.with_count(count),),'held_throw'):
                    await c.send(ContainerContent(inv.state,tuple(inv.slots),inv.cursor))
            else:await self.correct(player,p.location)
            await c.send(BlockAck(p.sequence))
        elif isinstance(p,(CraftRecipeRequest,RecipeBookState,RecipeSeen,EntityInteract)):return
        else:
            # No world policy handled the action. Settle client prediction.
            if isinstance(p,UseItemOn):await self.correct(player,p.location)
            if p.sequence>=0:await c.send(BlockAck(p.sequence))

