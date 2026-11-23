"""Bounded, world-owned drops with lazy retries. Shared by optional death policies."""
from dataclasses import dataclass
import math
from ..deadlines import DeadlineQueue
from ..world.death import payload_cost

@dataclass(slots=True,eq=False)
class WorldLoot:
    instance:object
    position:tuple
    epoch:int
    specs:tuple=()
    values:tuple=()
    cost:int=0
    accounted:bool=False
    pickup_at:float=0.
    items_expire:float=0.
    xp_expire:float=0.
    exact_xp:bool=False


class WorldLootDelivery:
    def __init__(self, items, experience, *, max_pending, max_pending_bytes, batch_size,
                 retry_interval, auto_tick, clock):
        for name, value, lo, hi in (('max_pending', max_pending, 1, 1024),
                ('max_pending_bytes', max_pending_bytes, 64, 67108864), ('batch_size', batch_size, 1, 128)):
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError('invalid ' + name)
        if not math.isfinite(retry_interval) or not .05 <= retry_interval <= 10:
            raise ValueError('retry_interval must be .05..10')
        self.items, self.experience, self.clock = items, experience, clock
        self.max_pending_bytes, self.retry_interval = max_pending_bytes, retry_interval
        self.batch_size = batch_size
        self.queue = DeadlineQueue(self._retry, capacity=max_pending, fanout=4, auto=auto_tick, clock=clock)
        self._pending, self._flushing = set(), set()
        self._payload_bytes = self._epoch = 0
        self._active = False

    @property
    def pending_count(self):return len(self._pending)
    @property
    def pending_bytes(self):return self._payload_bytes
    @property
    def worker_error(self):return self.queue.error
    def resume(self):self.queue.resume()
    async def tick(self):return await self.queue.step()

    def _charge(self,record):
        cost=payload_cost(record.specs,record.values)
        difference=cost-record.cost if record.accounted else cost
        if self._payload_bytes+difference>self.max_pending_bytes:raise MemoryError('death loot payload limit reached')
        self._payload_bytes+=difference;record.cost=cost;record.accounted=True

    def _release(self,record):
        if record.accounted and record.epoch==self._epoch:self._payload_bytes-=record.cost
        record.accounted=False;record.cost=0

    async def _retry(self,record):
        if not self._active or record not in self._pending or record in self._flushing:return
        self._flushing.add(record)
        try:
            if self.server.instances.get(record.instance.name) is not record.instance:
                self._finish(record);return
            now=self.clock()
            if now>=record.items_expire:record.specs=()
            if now>=record.xp_expire:record.values=()
            item_batch=xp_batch=None
            try:
                room = (max(0,self.items.max_items-len(self.items._items)-self.items.reserved_count)
                        if record.specs else 0)
                take=min(len(record.specs),room,self.batch_size)
                if take:
                    item_batch=self.items.reserve(record.instance,record.specs[:take],pickup_delay=max(0.,record.pickup_at-now),
                        lifetime=record.items_expire-now,allow_outside_height=True)
                    item_batch.prepare();item_batch.commit();record.specs=record.specs[take:]
                if record.values and self.experience is not None:
                    room=min(self.batch_size,max(1,self.experience.max_items-len(self.experience._items)-self.experience.reserved_count))
                    values=record.values[:room]
                    options={'exact_values':True} if record.exact_xp else {}
                    try:xp_batch=self.experience.reserve(record.instance,values,record.position,
                        lifetime=record.xp_expire-now,allow_outside_height=True,**options)
                    except MemoryError:pass
                    if xp_batch is not None:
                        xp_batch.commit();record.values=record.values[len(values):]
                self._charge(record)
                if not record.specs and not record.values:self._finish(record)
                elif self._active:self.queue.set(record,now+self.retry_interval)
                if item_batch is not None:await item_batch.publish()
                if self._active and xp_batch is not None:await xp_batch.publish()
            finally:
                if item_batch is not None:item_batch.abort()
                if xp_batch is not None:xp_batch.abort()
        finally:self._flushing.discard(record)

    def _finish(self,record):
        self._pending.discard(record);self.queue.discard(record);self._release(record)
        if not self._pending:self._pending.clear()

    async def close(self):
        self._active=False;self._epoch+=1
        await self.queue.close()
        self._pending.clear();self._flushing.clear();self._payload_bytes=0
