import asyncio
import unittest
from mcserver.deadlines import DeadlineQueue
from test_survival import Clock


class DeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_reserved_and_running_keys_share_the_capacity(self):
        clock=Clock();calls=[]
        async def callback(key):calls.append(key)
        queue=DeadlineQueue(callback,capacity=1,auto=False,clock=clock)
        reservation=queue.reserve('one')
        with self.assertRaises(MemoryError):queue.reserve('two')
        reservation.commit(clock());await queue.step();self.assertEqual(calls,['one'])
        self.assertFalse(queue.slots);await queue.close()
    async def test_replacements_keep_only_the_latest_deadline_and_bound_heap(self):
        clock=Clock();calls=[]
        async def callback(key):calls.append(key)
        queue=DeadlineQueue(callback,auto=False,clock=clock)
        for index in range(1000):queue.set('one',clock()+index)
        self.assertLessEqual(len(queue.heap),66);clock.advance(999);await queue.step()
        self.assertEqual(calls,['one']);self.assertFalse(queue.heap);self.assertFalse(queue.slots)
        await queue.close()
    async def test_running_callback_reschedules_once_and_blocks_capacity(self):
        clock=Clock();calls=[]
        async def callback(key):
            calls.append(key)
            with self.assertRaises(MemoryError):queue.reserve('other')
            if len(calls)==1:queue.set(key,clock()+1)
        queue=DeadlineQueue(callback,capacity=1,auto=False,clock=clock);queue.set('one',clock())
        await queue.step();self.assertEqual(queue.slots,{'one':1})
        clock.advance(1);await queue.step();self.assertEqual(calls,['one','one']);self.assertFalse(queue.slots)
        await queue.close()
    async def test_failure_pauses_and_retains_work_for_explicit_retry(self):
        clock=Clock();failed=True
        async def callback(key):
            if failed:raise ValueError('policy failure')
        queue=DeadlineQueue(callback,auto=False,clock=clock);queue.set('one',clock())
        await queue.step();self.assertIn('policy failure',queue.error);self.assertIn('one',queue.pending)
        failed=False;clock.advance(1);queue.resume();await queue.step();self.assertFalse(queue.slots)
        await queue.close()
    async def test_reentrant_close_from_callback_child_does_not_wait_for_itself(self):
        clock=Clock()
        async def callback(key):
            async def child():await queue.close()
            await asyncio.create_task(child())
        queue=DeadlineQueue(callback,clock=clock);queue.set('one',clock());worker=queue.worker
        await asyncio.wait_for(worker,1.);self.assertFalse(queue.pending);self.assertFalse(queue.slots);self.assertIsNone(queue.worker)
    async def test_automatic_queue_creates_no_idle_task_and_releases_unstarted_task(self):
        async def callback(key):pass
        queue=DeadlineQueue(callback);self.assertIsNone(queue.worker)
        queue.set('one',queue.clock()+10);self.assertIsNotNone(queue.worker)
        await queue.close();self.assertIsNone(queue.worker);self.assertFalse(queue.slots)
