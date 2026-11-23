"""Opt-in player inventory. Client predictions are never authoritative."""
from ..protocol.packets.gameplay import ItemStack


class InventoryClicks:
    """Shared bounded click operations; subclasses supply their slot layout."""
    __slots__=()
    creative=False

    def valid_slot(self,slot):return slot in self.slot_range()
    def slot_range(self):return range(1,46)
    def quick_move_targets(self,slot):return range(36,45) if 9<=slot<36 else range(9,36)
    def hotbar_slot(self,button):return 45 if button==40 else 36+button
    def capacity(self,slot,item,data):return data.item_stacks[item.item_id]
    def equipment_target(self,slot,item,data):return None

    def _merge(self,item,targets,data):
        remaining=item.count
        for empty in (False,True):
            for target in targets:
                old=self.slots[target]
                if empty and old is None:
                    n=min(remaining,self.capacity(target,item,data))
                elif not empty and item.same_item(old):
                    n=min(remaining,self.capacity(target,item,data)-old.count)
                else: continue
                if n<=0: continue
                self.slots[target]=item.with_count((old.count if old else 0)+n)
                remaining-=n
                if not remaining: return None
        return item.with_count(remaining)

    def click(self,slot,button,mode,data,*,drops=None,creative=None):
        """Return True when a content response is due; intermediate drag is silent."""
        valid=self.valid_slot(slot)
        creative=self.creative if creative is None else bool(creative)
        old=self.slots[slot] if valid else None
        cursor=self.cursor
        if mode!=5:
            self.drag=-1; self.drag_slots=0
        if mode==0 and button in (0,1):
            if slot==-999:
                if cursor:
                    if drops is not None:drops.append(cursor.with_count(cursor.count if button==0 else 1))
                    self.cursor=None if button==0 or cursor.count==1 else cursor.with_count(cursor.count-1)
            elif valid:
                if cursor is None:
                    n=(old.count+1)//2 if old and button else (old.count if old else 0)
                    self.cursor=old.with_count(n) if old else None
                    self.slots[slot]=old.with_count(old.count-n) if old and old.count>n else None
                elif old is None or cursor.same_item(old):
                    cap=max(0,self.capacity(slot,cursor,data)-(old.count if old else 0))
                    n=min(cap,1 if button else cursor.count)
                    if n:
                        self.slots[slot]=cursor.with_count((old.count if old else 0)+n)
                        self.cursor=cursor.with_count(cursor.count-n) if cursor.count>n else None
                elif self.capacity(slot,cursor,data)>=cursor.count:
                    self.cursor,self.slots[slot]=old,cursor
        elif mode==1 and valid and old:
            targets=self.quick_move_targets(slot)
            armor=self.equipment_target(slot,old,data)
            remaining=self._merge(old,(armor,),data) if armor is not None else old
            self.slots[slot]=self._merge(remaining,targets,data) if remaining else None
        elif mode==2 and valid and (0<=button<=8 or button==40):
            target=self.hotbar_slot(button)
            other=self.slots[target]
            if (other is None or self.capacity(slot,other,data)>=other.count) and (old is None or self.capacity(target,old,data)>=old.count):
                self.slots[slot],self.slots[target]=other,old
        elif mode==3 and creative and valid and old and button==2:
            self.cursor=old.with_count(data.item_stacks[old.item_id])
        elif mode==4 and valid and old and button in (0,1):
            if drops is not None:drops.append(old.with_count(old.count if button==1 else 1))
            self.slots[slot]=None if button==1 or old.count==1 else old.with_count(old.count-1)
        elif mode==5:
            kind,stage=button//4,button%4
            if kind not in (0,1,2) or (kind==2 and not creative) or stage==3:
                self.drag=-1; self.drag_slots=0
            elif stage==0:
                self.drag=kind; self.drag_slots=0
                return False
            elif stage==1 and self.drag==kind:
                if valid and cursor and (old is None or cursor.same_item(old)) and self.capacity(slot,cursor,data)>0:self.drag_slots|=1<<slot
                return False
            elif stage==2 and self.drag==kind and cursor:
                targets=[i for i in self.slot_range() if self.drag_slots&(1<<i)]
                amount=(cursor.count//len(targets) if kind==0 else 1) if targets else 0
                remaining=cursor.count
                for i in targets:
                    old=self.slots[i]; count=old.count if old else 0
                    if old and not cursor.same_item(old):continue
                    cap=max(0,self.capacity(i,cursor,data)-count)
                    n=cap if kind==2 else min(amount,cap,remaining)
                    if n:
                        self.slots[i]=cursor.with_count(count+n)
                        if kind!=2: remaining-=n
                self.cursor=cursor.with_count(remaining) if remaining else None
                self.drag=-1; self.drag_slots=0
        elif mode==6 and cursor:
            remaining=data.item_stacks[cursor.item_id]-cursor.count
            for i in self.slot_range():
                old=self.slots[i]
                if old and cursor.same_item(old) and remaining:
                    n=min(old.count,remaining); remaining-=n
                    self.slots[i]=old.with_count(old.count-n) if old.count>n else None
                    self.cursor=cursor.with_count(self.cursor.count+n)
        self.bump()
        return True


class PlayerInventory(InventoryClicks):
    __slots__=('slots','selected','cursor','state','drag','drag_slots','sneaking','flying','notified_state','notified_selected')

    def __init__(self):
        self.slots=[None]*46
        self.selected=0
        self.cursor=None
        self.state=0
        self.drag=-1
        self.drag_slots=0
        self.sneaking=self.flying=False
        self.notified_state=self.notified_selected=-1

    @property
    def held(self): return self.slots[36+self.selected]

    def bump(self): self.state=(self.state+1)&0x7fffffff

    def capacity(self,slot,item,data):
        if 5<=slot<=8:return 1 if data.item_info(item.item_id)[1]==slot-4 else 0
        return data.item_stacks[item.item_id]

    def equipment_target(self,slot,item,data):
        armor=data.item_info(item.item_id)[1]
        return armor+4 if 9<=slot<45 and armor and self.slots[armor+4] is None else None


class CreativeInventory(PlayerInventory):
    __slots__=()
    creative=True



def snapshot(inventory):
    return inventory.state,tuple(inventory.slots),inventory.cursor


def copy_inventory(inventory):
    from copy import copy
    plan=copy(inventory)
    plan.slots=inventory.slots.copy()
    return plan


def fill_inventory(inventory,slot,source,product,creative,data):
    """Return a private inventory plan and the survival-only overflow."""
    plan=copy_inventory(inventory)
    targets=(*range(36,45),*range(9,36))
    if creative:
        if not any(product.same_item(item) for item in plan.slots[5:46]):
            plan._merge(product,targets,data)
        return plan,None
    if source.count==1:
        plan.slots[slot]=product
        return plan,None
    plan.slots[slot]=source.with_count(source.count-1)
    return plan,plan._merge(product,targets,data)


async def prepare_drops(player,inventory,stacks,reason,*,origin=None,velocity=None):
    """Return a reserved atomic batch, or None. The caller must commit/abort it."""
    from ..events import ItemDropEvent
    events=player.connection.server.events
    if not stacks or not events.has(ItemDropEvent):return None
    instance,position=player.instance,player.position
    stacks=tuple(stacks)
    event=ItemDropEvent(player,inventory,instance,stacks,reason,origin=origin,velocity=velocity)
    try:
        await events.emit(event)
        batch=event.batch
        if (event.cancelled or event.stacks!=stacks or player.connection.closing or player.instance is not instance or
            (reason not in ('container_close','inventory_close') and not player.can_interact) or
            player.position!=position or batch is None or not batch.valid()):
            if batch is not None:batch.abort()
            return None
        try:batch.prepare()
        except (RuntimeError,OverflowError):
            batch.abort();return None
        return batch
    except BaseException:
        if event.batch is not None:event.batch.abort()
        raise
