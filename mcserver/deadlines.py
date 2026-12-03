"""Explicit, bounded deadlines for opt-in policies; creates no idle task."""
import asyncio
from contextvars import ContextVar
import heapq
import itertools
import math
import time

_OWNER=ContextVar('deadline_callback_owner',default=None)
_NO_RESERVED_KEY=object()


class DeadlineReservation:
    __slots__=('queue','key','epoch','done')
    def __init__(self,queue,key):self.queue,self.key,self.epoch,self.done=queue,key,queue.epoch,False
    def valid(self):return not self.done and self.queue.active and self.queue.epoch==self.epoch
    def abort(self):
        if not self.done and self.queue.epoch==self.epoch:self.queue._release(self.key)
        self.done=True
    def commit(self,deadline,*,priority=0):
        if not self.valid():raise RuntimeError('deadline reservation expired')
        if not math.isfinite(deadline):raise ValueError('finite deadline required')
        if type(priority) is not int:raise ValueError('integer priority required')
        queue=self.queue
        if queue.auto:asyncio.get_running_loop()
        if self.key in queue.pending:queue._release(self.key)
        serial=next(queue.serial);queue.pending[self.key]=(deadline,serial)
        heapq.heappush(queue.heap,(deadline,priority,serial,self.key));self.done=True
        queue._compact();queue.wake.set();queue._ensure_worker()


class DeadlineQueue:
    """One deadline per key, <=fanout temporary callbacks, optional manual step.

    Reserving a key before an async prepare hook protects a later no-yield
    commit from capacity races. Running callbacks count against capacity too.
    Callbacks reschedule themselves only while work remains. Failed work is
    retained and pauses the queue for explicit inspection/resume.
    """
    def __init__(self,callback,*,capacity=1024,fanout=16,auto=True,clock=time.monotonic,reserved_key=_NO_RESERVED_KEY):
        if type(capacity) is not int or not 1<=capacity<=16384:raise ValueError('capacity must be 1..16384')
        if type(fanout) is not int or not 1<=fanout<=16:raise ValueError('fanout must be 1..16')
        self.callback,self.capacity,self.fanout,self.auto,self.clock=callback,capacity,fanout,bool(auto),clock
        self._reserved_key=reserved_key
        self.pending={};self.slots={};self.running={};self.heap=[];self.serial=itertools.count()
        self.active=True;self.epoch=0;self.worker=None;self.error=None
        self.wake=asyncio.Event();self.lock=asyncio.Lock()

    def reserve(self,key):
        if not self.active:raise RuntimeError('deadline queue is closed')
        if key not in self.slots and len(self.slots)>=self.capacity:
            # A shared batch may need to run even while all ordinary timers are held.
            reserved=self._reserved_key
            if reserved is _NO_RESERVED_KEY or (key!=reserved and len(self.slots)-(reserved in self.slots)>=self.capacity):
                raise MemoryError('deadline key limit reached')
        self.slots[key]=self.slots.get(key,0)+1
        return DeadlineReservation(self,key)

    def set(self,key,deadline,*,priority=0):
        reservation=self.reserve(key)
        try:reservation.commit(deadline,priority=priority)
        finally:reservation.abort()

    def _release(self,key):
        count=self.slots[key]-1
        if count:self.slots[key]=count
        else:
            self.slots.pop(key)
            if not self.slots:self.slots.clear()

    def discard(self,key):
        if self.pending.pop(key,None) is not None:self._release(key)
        self._compact();self.wake.set()

    def _compact(self):
        if not self.pending:self.heap.clear();self.pending.clear()
        elif len(self.heap)>2*len(self.pending)+64:
            self.heap=[entry for entry in self.heap if self._scheduled(entry)];heapq.heapify(self.heap)

    def _scheduled(self,entry):
        deadline,_,serial,key=entry
        return self.pending.get(key)==(deadline,serial)

    def _trim(self):
        while self.heap and not self._scheduled(self.heap[0]):heapq.heappop(self.heap)

    async def _execute(self,key,epoch,priority):
        task=asyncio.current_task();token=_OWNER.set((self,task))
        try:await self.callback(key)
        except BaseException as error:
            if self.active and self.epoch==epoch:
                self.set(key,self.clock()+.05,priority=priority)
                if not isinstance(error,asyncio.CancelledError):self.error=f'{type(error).__name__}: {error}'
            if not isinstance(error,Exception):raise
        finally:
            _OWNER.reset(token)
            if self.epoch==epoch:
                self.running.pop(key,None);self._release(key)

    async def step(self):
        if not self.active or self.error:return 0
        owner=_OWNER.get()
        if owner is not None and owner[0] is self:raise RuntimeError('reentrant deadline step')
        async with self.lock:
            self._trim();selected=[];now=self.clock();epoch=self.epoch
            while self.heap and self.heap[0][0]<=now and len(selected)<self.fanout:
                deadline,priority,serial,key=heapq.heappop(self.heap)
                if self.pending.get(key)!=(deadline,serial):continue
                self.pending.pop(key);selected.append((key,priority))
            for key,priority in selected:
                self.running[key]=asyncio.create_task(self._execute(key,epoch,priority),name='deadline-callback')
            if selected:await asyncio.gather(*(self.running[key] for key,_ in selected),return_exceptions=True)
            self._compact();return len(selected)

    def _ensure_worker(self):
        if self.active and self.auto and self.pending and self.worker is None and not self.error:
            self.worker=asyncio.create_task(self._run(),name='policy-deadlines')

    async def _run(self):
        try:
            while self.active and self.auto and self.pending and not self.error:
                self.wake.clear();await self.step();self._trim()
                if not self.heap or self.error:break
                delay=max(0.,self.heap[0][0]-self.clock())
                if delay==0:await asyncio.sleep(0)
                else:
                    try:await asyncio.wait_for(self.wake.wait(),delay)
                    except asyncio.TimeoutError:pass
        finally:self.worker=None

    def resume(self):
        if not self.active:raise RuntimeError('deadline queue is closed')
        self.error=None;self.wake.set();self._ensure_worker()

    async def close(self):
        self.active=False;self.epoch+=1;self.wake.set()
        owner=_OWNER.get();own_job=owner[1] if owner is not None and owner[0] is self else None
        current=asyncio.current_task();jobs=tuple(job for job in self.running.values() if job is not own_job and job is not current)
        for job in jobs:job.cancel()
        if jobs:await asyncio.gather(*jobs,return_exceptions=True)
        worker=self.worker
        if worker is not None and worker is not current and own_job is None:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
            if self.worker is worker:self.worker=None
        self.pending.clear();self.heap.clear();self.slots.clear();self.running.clear()
