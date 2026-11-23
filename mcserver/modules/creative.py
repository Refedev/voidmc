"""Opt-in creative world policy; canonical inventory is a separate component."""
from ..events import InventoryPacketEvent
from ..protocol.packets.gameplay import PlayerDigging,UseItem,UseItemOn,BlockAck
from .player_inventory import PlayerInventoryModule
from .block_interaction import BlockInteractionEngine
from .block_rules import PlanRejected


class CreativeModule(BlockInteractionEngine):
    def __init__(self,reach=6.0,*,rules=True,inventory=None):
        self._owns_inventory=inventory is None
        provider=PlayerInventoryModule(game_modes=(1,)) if inventory is None else inventory
        super().__init__(provider,reach,rules=rules)

    @property
    def inventory_owner(self):return self.inventory

    def __getattr__(self,name):
        provider=self.__dict__.get('inventory')
        if provider is not None:return getattr(provider,name)
        raise AttributeError(name)

    def setup(self,context):
        if self._owns_inventory:self.inventory.setup(context)
        else:
            parent=self.inventory._context
            if parent is None or parent._closed or parent.server is not context.server:raise ValueError('install the inventory provider first')
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        self.bind(context);context.on(InventoryPacketEvent,self.on_packet)

    async def packet(self,event):return await self.inventory.packet(event)

    async def on_packet(self,event):
        if event.handled or not self.accepts(event.player):return
        player,inv,p=event.player,event.inventory,event.packet
        if self.inventories.get(player) is not inv:return
        if isinstance(p,PlayerDigging) and p.status in (0,1,2):
            event.handled=True
            if p.sequence<0:return
            try:
                if p.status in (0,2) and self.reachable(player,p.location):
                    held=inv.held
                    if held is not None and self.data.item_info(held.item_id)[4]:
                        await self.correct(player,p.location);return
                    if self.rules is None:await self.edit(player,p.location,0,True)
                    else:
                        try:await self._commit_plan(player,self.rules.break_block(player.instance,p.location))
                        except PlanRejected:await self.correct(player,p.location)
                else:await self.correct(player,p.location)
            finally:await player.connection.send(BlockAck(p.sequence))
        elif isinstance(p,UseItemOn):
            event.handled=True;await self._use_item_on(player,inv,p)
        elif isinstance(p,UseItem):
            event.handled=True;await self._use_item(player,inv,p)
