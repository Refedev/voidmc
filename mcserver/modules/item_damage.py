"""Canonical item-damage preparation and latest-state client repair."""
import asyncio
from ..events import PlayerEntityEvent
from ..protocol.packets.vitals import EntityStatus
from ..statistics import award_stat
from ..world.durability import damage_stack


async def publish_damage(provider,player,slot,broken):
    await publish_equipment_damage(provider,player,((slot,broken,47),))


async def publish_equipment_damage(provider,player,changes):
    """Batch break effects, then repair the latest canonical inventory once."""
    try:
        packets=tuple(EntityStatus(player.entity_id,status) for _,broken,status in changes if broken)
        if packets and not player.connection.closing:
            for packet in packets:
                await asyncio.wait_for(player.connection.send(packet),.25)
            events = player.connection.server.events
            if events.has(PlayerEntityEvent):
                await events.emit(PlayerEntityEvent(player,packets,.25))
    finally:
        if not player.connection.closing:
            await provider.refresh_inventory(player)
            if provider.menu_token(player) is not None:
                for slot,_,_ in changes:await provider.sync_player_slot(player,slot)


class ItemDamagePlan:
    __slots__=('provider','player','inventory','slot','item','after','state','selected','mode','committed')

    def __init__(self,provider,player,amount,unbreaking_id,rng):
        self.provider,self.player = provider,player
        self.inventory = inv = provider.inventories[player]
        self.slot = 36+inv.selected
        self.item = inv.held
        self.state,self.selected = inv.state,inv.selected
        self.mode = player.game_mode
        maximum = provider.data.item_info(self.item.item_id)[0] if self.item is not None else 0
        self.after = (self.item if player.game_mode==1 else
                      damage_stack(self.item,amount,maximum,unbreaking_id,rng))
        self.committed = False

    def valid(self):
        p,inv = self.provider,self.inventory
        return (not self.committed and not p._context._closed and
                p.inventories.get(self.player) is inv and inv.state==self.state and
                self.player.game_mode==self.mode and
                inv.selected==self.selected and inv.slots[self.slot]==self.item)

    def commit(self):
        # An application damage-commit observer may replace equipment. Preserve
        # its new item instead of applying an old plan to a different source.
        if not self.valid():return
        if self.item!=self.after:
            self.inventory.slots[self.slot] = self.after
            self.inventory.bump()
            if self.after is None:award_stat(self.player,'broken',self.item.item_id)
        self.committed = True

    async def publish(self):
        if self.committed and self.item!=self.after and not self.provider._context._closed:
            await publish_damage(self.provider,self.player,self.slot,self.after is None)
