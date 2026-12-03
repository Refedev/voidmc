"""Validated native entity right-click dispatch, with optional game policies."""
import math
from ..events import InventoryPacketEvent,PlayerEntityInteractEvent
from ..protocol.packets.gameplay import EntityInteract
from ..world.experience import f32
from .inventory import snapshot

class EntityInteractionModule:
    def __init__(self,inventory,entities,*,vitals=None,max_pending=64):
        if type(max_pending) is not int or not 1<=max_pending<=1024:raise ValueError('invalid interaction budget')
        self.inventory=getattr(inventory,'inventory_owner',inventory)
        self.entities,self.vitals,self.max_pending=entities,vitals,max_pending
        self._active=False;self._context=None;self._pending=set()

    def setup(self,context):
        parents=(self.inventory._context,self.entities._context)
        if (self._context is not None or any(p is None or p._closed or p.server is not context.server for p in parents)
            or not self.entities._active):raise ValueError('install matching inventory and living entities first')
        if self.vitals is not None:
            if not self.vitals._active or self.vitals.server is not context.server:raise ValueError('install matching vitality first')
            parents+=self.vitals._context,
        if getattr(self.inventory,'_entity_interactions',None) is not None:raise ValueError('interaction provider already installed')
        self._active=True;self._context=context;self.inventory._entity_interactions=self
        context.add_cleanup(self._clear)
        for parent in parents:context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent,self.on_packet,priority=-15)

    def _clear(self):
        self._active=False;self._pending.clear()
        if getattr(self.inventory,'_entity_interactions',None) is self:del self.inventory._entity_interactions

    def _reachable(self,player,inv,entity):
        if not self.entities.visible_to(player,entity) or entity.dead:return False
        motion=getattr(player.connection.server,'_player_motion',None)
        state=motion._states.get(player) if motion is not None else None
        pose=state.pose if state is not None else 'crouching' if inv.sneaking else 'standing'
        px,py,pz=player.position
        eye=px,py+f32(.4 if pose=='swimming' else 1.27 if pose=='crouching' else 1.62),pz
        x,y,z=entity.position;radius=f32(entity.width)/2
        lo=x-radius,y,z-radius
        hi=x+radius,y+f32(entity.height),z+radius
        distance=sum(max(lo[i]-eye[i],eye[i]-hi[i],0.)**2 for i in range(3))
        return distance<(8. if player.game_mode==1 else 6.)**2

    async def on_packet(self,event):
        packet=event.packet
        if event.handled or not isinstance(packet,EntityInteract):return
        event.handled=True
        player,inv=event.player,event.inventory
        if (not self._active or player in self._pending or len(self._pending)>=self.max_pending or packet.hand not in (0,1)
            or not all(math.isfinite(v) for v in packet.location) or player.game_mode==3
            or self.inventory.inventories.get(player) is not inv or not self.inventory._active_in(player,player.instance)
            or self.inventory.menu_token(player) is not None):return
        inv.sneaking=packet.sneaking
        entity=self.entities.get(packet.entity_id)
        if entity is None or not self._reachable(player,inv,entity):return
        item=inv.slots[45 if packet.hand else 36+inv.selected]
        before=snapshot(inv);revision=entity._revision;kind=entity.kind
        pose=player.position,player.movement_epoch,player.game_mode
        def valid():
            return (self._active and not self._context._closed and self.inventory._active_in(player,entity.instance)
                    and self.inventory.inventories.get(player) is inv and snapshot(inv)==before
                    and (player.position,player.movement_epoch,player.game_mode)==pose and entity._revision==revision
                    and entity.kind is kind and self.inventory.menu_token(player) is None and self._reachable(player,inv,entity)
                    and (self.vitals is None or self.vitals.can_act(player)))
        self._pending.add(player)
        try:
            if not valid():return
            values=player,entity,packet.hand,packet.location,packet.sneaking,item
            request=PlayerEntityInteractEvent(*values)
            events=player.connection.server.events
            if events.has(PlayerEntityInteractEvent):await events.emit(request)
            if request.cancelled or request.handled:return
            if (request.player,request.entity,request.hand,request.location,request.sneaking,request.item)!=values or not valid():return
            if entity.kind.name=='creeper':
                creepers=getattr(self.entities,'_creepers',None)
                if creepers is not None and await creepers.use_igniter(self.inventory,player,inv,entity,item,packet.hand):return
            eggs=getattr(self.inventory,'_spawn_eggs',None)
            if eggs is not None and eggs._active and item is not None and item.item_id in eggs.data:
                await eggs.use(player,inv,packet,item,target=entity)
                return
            animals=getattr(self.inventory,'_farm_animals',None)
            if animals is not None and animals._active:
                if await animals.feed(player,inv,entity,item,packet.hand):return
            products=getattr(self.inventory,'_animal_products',None)
            if products is not None and products._active:
                await products.use(player,inv,entity,item,packet.hand)
        finally:self._pending.discard(player)
