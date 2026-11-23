"""Prepared ownership transfer for canonical inventory and optional UI sources."""
from .inventory import snapshot

_EMPTY_ROOT=(None,)*46


class InventoryClearPlan:
    __slots__=('provider','player','inventory','before','pending','sources','parts','items','done')

    def __init__(self,provider,player):
        inv=provider.inventories.get(player)
        if inv is None:raise ValueError('player has no canonical inventory')
        self.provider,self.player,self.inventory=provider,player,inv
        self.before=snapshot(inv);self.pending=provider.pending_items(player)
        self.sources = provider._owned_sources
        self.parts=tuple(part for _,prepare in self.sources if (part:=prepare(player)) is not None)
        items=[item for item in inv.slots[1:] if item is not None]
        if inv.cursor is not None:items.append(inv.cursor)
        items.extend(self.pending)
        for part in self.parts:
            if len(items)+len(part.items)>128:raise MemoryError('owned inventory stack limit reached')
            items.extend(part.items)
        if len(items)>128:raise MemoryError('owned inventory stack limit reached')
        if any(not provider.data.valid_item(item) for item in items):raise ValueError('invalid owned item')
        self.items=tuple(items);self.done=False

    def valid(self):
        p=self.provider
        return (not self.done and p._context is not None and not p._context._closed and
                p.inventories.get(self.player) is self.inventory and snapshot(self.inventory)==self.before and
                p._owned_sources is self.sources and p.pending_items(self.player)==self.pending and
                all(part.valid() for part in self.parts))

    def commit(self):
        """No-yield transfer; prepared source commits must not fail or await."""
        if not self.valid():raise RuntimeError('inventory ownership plan is stale')
        for part in self.parts:part.commit()
        inv=self.inventory;inv.slots[:]=_EMPTY_ROOT;inv.cursor=None;inv.drag=-1;inv.drag_slots=0
        self.provider._returns.pop(self.player,None);self.provider._watch_returns()
        inv.bump();self.done=True
