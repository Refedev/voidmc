import asyncio
import json
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcserver import (Server,ServerConfig,PlatformGenerator,BlocksChangedEvent,ItemDropEvent,
    ItemPickupEvent,CommandEvent,PlayerLoginEvent,PlayerLeaveEvent,InventoryChangeEvent,PlayerPositionEvent,BlockInteractEvent)
from mcserver.modules.creative import CreativeModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.entities import SpawnEntity,SpawnPlayer,EntityVelocity,EntityMetadata,CollectItem
from mcserver.protocol.packets.gameplay import (ItemStack,PlayerDigging,ContainerClick,CloseContainer,
    SetCreativeSlot,UseItem,write_position)
from mcserver.protocol.vectors import write_lp_vec3,read_lp_vec3
from test_visibility import RecordingClient
from test_containers import contents
from mcserver.log import get_logger


class Clock:
    def __init__(self):self.now=1000.
    def __call__(self):return self.now
    def advance(self,seconds):self.now+=seconds


def metadata(body):
    r=PacketReader(body);entity=r.read_varint();entries={}
    while True:
        key=r.read_ubyte()
        if key==255:break
        kind=r.read_varint()
        if kind==7:
            count=r.read_varint();item=ItemStack(r.read_varint(),count)
            if r.read_varint() or r.read_varint():raise AssertionError('unexpected item components')
            value=item
        elif kind==8:value=r.read_bool()
        else:raise AssertionError('unexpected item metadata type')
        entries[key]=(kind,value)
    if r.remaining():raise AssertionError('metadata tail')
    return entity,entries


def spawn(body):
    r=PacketReader(body)
    result={'id':r.read_varint(),'uuid':r.read_bytes(16),'type':r.read_varint(),
            'position':(r.read_double(),r.read_double(),r.read_double())}
    result['velocity']=read_lp_vec3(r)
    result['angles']=(r.read_ubyte(),r.read_ubyte(),r.read_ubyte());result['data']=r.read_varint()
    if r.remaining():raise AssertionError('spawn tail')
    return result


class ItemCodecTests(unittest.TestCase):
    def test_lpvec_wire_matches_independent_upstream_fixtures(self):
        reference=json.loads((Path(__file__).parent/'data/item_wire.json').read_text(encoding='utf-8'))
        for row in reference['vectors']:
            vector=tuple(float(value) for value in row['input'])
            w=PacketWriter();write_lp_vec3(w,vector)
            self.assertEqual(w.getvalue().hex(),row['hex'],vector)
            r=PacketReader(bytes.fromhex(row['hex']));actual=read_lp_vec3(r);self.assertEqual(r.remaining(),0)
            clean=tuple(0. if math.isnan(v) else max(-17179869183.,min(17179869183.,v)) for v in vector)
            scale=max(1,math.ceil(max(map(abs,clean))))
            for a,b in zip(actual,clean):self.assertAlmostEqual(a,b,delta=scale/32766+1e-8)
        for name,cls in (('spawn_entity',SpawnEntity),('entity_velocity',EntityVelocity),('collect',CollectItem)):
            self.assertEqual(cls.ID,reference['ids'][name])
    def test_item_spawn_and_slot_metadata_use_target_26_1_fields(self):
        import uuid
        identity=uuid.UUID(int=123)
        w=PacketWriter();SpawnEntity(12,identity,71,-1.5,64.,2.5,0,0,(.3,.1,0.)).write(w)
        result=spawn(w.getvalue())
        self.assertEqual((result['id'],result['uuid'],result['type'],result['position'],result['data']),(12,identity.bytes,71,(-1.5,64.,2.5),0))
        w=PacketWriter();EntityMetadata(12,((8,7,ItemStack(1,7)),(5,8,True))).write(w)
        self.assertEqual(metadata(w.getvalue()),(12,{8:(7,ItemStack(1,7)),5:(8,True)}))
        w=PacketWriter();CollectItem(12,4,7).write(w)
        self.assertEqual(w.getvalue(),b'\x0c\x04\x07')
        self.assertEqual(SpawnPlayer.ID,SpawnEntity.ID)


class ItemStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=16))
        self.creative=CreativeModule(rules=False);self.provider=self.server.install(self.creative)
        self.clock=Clock();self.module=ItemEntitiesModule(self.creative,auto_tick=False,clock=self.clock,work_ms=100,lifetime=10)
        self.handle=self.server.install(self.module)
    async def asyncTearDown(self):await self.server.shutdown()
    async def step(self,count=1):
        for _ in range(count):self.clock.advance(.05);await self.module.tick()
    async def test_reservation_budget_abort_and_atomic_commit(self):
        self.module.max_items=1
        batch=self.module.reserve(self.world,((ItemStack(1),(.5,65.,.5),(0.,0.,0.)),))
        self.assertEqual(self.module.reserved_count,1);self.assertFalse(self.module.items)
        with self.assertRaises(MemoryError):self.module.reserve(self.world,((ItemStack(1),(1.,65.,.5),(0.,0.,0.)),))
        batch.abort();batch.abort();self.assertEqual(self.module.reserved_count,0)
        batch=self.module.reserve(self.world,((ItemStack(1),(.5,65.,.5),(0.,0.,0.)),))
        items=batch.commit();batch.abort()
        self.assertEqual(len(items),1);self.assertEqual(len(self.module.items),1);self.assertEqual(self.module.reserved_count,0)
        with self.assertRaises(RuntimeError):batch.commit()
    async def test_invalid_later_spec_has_no_reservation_or_entity(self):
        for bad in ((ItemStack(1,65),(.5,65.,.5),(0.,0.,0.)),(ItemStack(1),(.5,65.,.5),(3.,0.,0.)),(ItemStack(1),(math.nan,65.,.5),(0.,0.,0.))):
            with self.assertRaises(ValueError):self.module.reserve(self.world,((ItemStack(1),(.5,65.,.5),(0.,0.,0.)),bad))
            self.assertEqual(self.module.reserved_count,0);self.assertFalse(self.module.items)
        with self.assertRaises(ValueError):self.module.reserve(self.world,[(ItemStack(1),(.5,65.,.5),(0.,0.,0.))]*129)
        self.assertEqual(self.module.reserved_count,0)
    async def test_closed_module_invalidates_pending_batch(self):
        batch=self.module.reserve(self.world,((ItemStack(1),(.5,65.,.5),(0.,0.,0.)),))
        await self.handle.aclose();self.assertFalse(batch.valid());batch.abort()
        self.assertEqual(self.module.reserved_count,0)
        with self.assertRaises(RuntimeError):batch.commit()
        self.assertFalse(self.provider._async_cleanups)
    async def test_fall_and_rest_on_platform_then_support_removal(self):
        item=await self.module.spawn(self.world,ItemStack(1),(.5,66.,.5),pickup_delay=20,lifetime=30)
        await self.step(100)
        self.assertAlmostEqual(item.y,64.,places=7);self.assertTrue(item.resting);self.assertFalse(self.module._moving)
        self.world.set_block(0,63,0,0)
        await self.server.events.emit(BlocksChangedEvent(self.world,(((0,63,0),1,0),)))
        await self.step()
        self.assertLess(item.y,64.);self.assertFalse(item.resting)
    async def test_real_slab_height_negative_coordinates_and_swept_wall(self):
        self.world.generator=SimpleNamespace(generate=lambda *args:None)
        self.world.set_block(-1,63,-1,13333)
        item=await self.module.spawn(self.world,ItemStack(1),(-.5,65.,-.5),pickup_delay=20,lifetime=30)
        await self.step(100)
        self.assertAlmostEqual(item.y,63.5,places=7);self.assertTrue(item.resting)
        self.world.set_block(1,64,0,1)
        fast=await self.module.spawn(self.world,ItemStack(2),(.5,64.,.5),(2.,0.,0.),pickup_delay=20)
        await self.step()
        self.assertLessEqual(fast.x,.875+1e-8)
    async def test_water_buoyancy_void_and_expiry(self):
        self.world.set_block(0,64,0,86,fluid=True)
        item=await self.module.spawn(self.world,ItemStack(1),(.5,64.2,.5),pickup_delay=20)
        await self.step(5);self.assertGreater(item.y,64.2)
        gone=await self.module.spawn(self.world,ItemStack(2),(5.,self.world.encoder.min_y-64.,5.))
        await self.step();self.assertFalse(gone.alive)
        self.clock.advance(11);await self.module.tick()
        self.assertFalse(item.alive);self.assertFalse(self.module._cells);self.assertFalse(self.module._moving)
    async def test_merge_conserves_counts_and_stack_cap(self):
        self.module.physics=False
        a=await self.module.spawn(self.world,ItemStack(1,40),(.5,64.,.5),pickup_delay=20)
        b=await self.module.spawn(self.world,ItemStack(1,30),(.6,64.,.5),pickup_delay=20)
        self.clock.advance(.6);await self.module.tick()
        self.assertEqual((a.stack.count,b.stack.count),(64,6))
        await self.module.remove(a);await self.module.remove(b)
        self.assertFalse(self.module._cells);self.assertFalse(self.module._watchers)
    async def test_no_worker_when_empty_and_auto_worker_stops_after_remove(self):
        self.assertIsNone(self.module._worker);self.assertFalse(self.module._watchers)
        self.module.auto_tick=True;self.module.physics=False
        item=await self.module.spawn(self.world,ItemStack(1),(.5,64.,.5),pickup_delay=20)
        worker=self.module._worker;self.assertIsNotNone(worker)
        await self.module.remove(item)
        await asyncio.wait_for(asyncio.shield(worker),1)
        self.assertIsNone(self.module._worker);self.assertIsNone(self.module._timer)
        self.assertFalse(self.module._watchers)


    async def test_embedded_item_exits_the_solid_shape_instead_of_falling_through(self):
        self.world.set_block(0,64,0,1)
        item=await self.module.spawn(self.world,ItemStack(2),(.5,64.5,.5),pickup_delay=20,lifetime=30)
        await self.step(20)
        r=.125;body=(item.x-r,item.y,item.z-r,item.x+r,item.y+.25,item.z+r)
        self.assertFalse(self.module._physics.data.intersects(1,(0,64,0),body))
        self.assertGreaterEqual(item.y,64.)
    async def test_large_removal_keeps_dense_motion_indices_consistent(self):
        drops=[(ItemStack(1),(i+.5,70.,.5),(0.,0.,0.)) for i in range(120)]
        with self.module.reserve(self.world,drops,pickup_delay=20) as batch:items=batch.commit()
        for item in items[::2]:await self.module.remove(item)
        self.assertEqual(len(self.module._moving),60)
        for i,entity_id in enumerate(self.module._moving):self.assertEqual(self.module._items[entity_id].moving_slot,i)
        for item in items[1::2]:await self.module.remove(item)
        self.assertFalse(self.module._moving);self.assertFalse(self.module._cells)



    async def test_real_worker_advances_motion_without_manual_tick(self):
        import time
        self.module.clock=time.monotonic;self.module.auto_tick=True
        item=await self.module.spawn(self.world,ItemStack(1),(.5,66.,.5),pickup_delay=20)
        await asyncio.sleep(.16)
        self.assertLess(item.y,66.);self.assertIsNone(self.module.worker_error)
        worker=self.module._worker;await self.module.remove(item)
        if worker is not None:await asyncio.wait_for(asyncio.shield(worker),1)
        self.assertIsNone(self.module._worker)



    async def test_idle_static_item_does_not_create_a_periodic_tick(self):
        import time
        self.module.clock=time.monotonic;self.module.auto_tick=True;self.module.physics=False
        with patch.object(self.module,'tick',wraps=self.module.tick) as tick:
            item=await self.module.spawn(self.world,ItemStack(1,64),(.5,64.,.5),pickup_delay=20,lifetime=30)
            await asyncio.sleep(.12)
            self.assertEqual(tick.call_count,1)
            worker=self.module._worker;await self.module.remove(item)
            if worker is not None:await asyncio.wait_for(asyncio.shield(worker),1)
    async def test_worker_failure_retains_items_and_does_not_restart_forever(self):
        import time
        self.module.clock=time.monotonic;self.module.auto_tick=True
        with patch.object(type(self.module._physics),'move',side_effect=RuntimeError('test physics failure')):
            with self.assertLogs(get_logger('items').name,level='ERROR'):
                item=await self.module.spawn(self.world,ItemStack(1),(.5,66.,.5),pickup_delay=20)
                worker=self.module._worker
                await asyncio.wait_for(asyncio.shield(worker),1)
        self.assertTrue(item.alive);self.assertFalse(self.module.auto_tick)
        self.assertEqual(self.module.worker_error,'test physics failure')
        self.assertIsNone(self.module._worker);self.assertIsNone(self.module._timer)



class ItemNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32));self.server.default_instance=self.world
        self.creative=CreativeModule();self.provider=self.server.install(self.creative)
        self.clock=Clock();self.module=ItemEntitiesModule(self.creative,auto_tick=False,physics=False,clock=self.clock,work_ms=100)
        self.handle=self.server.install(self.module)
        self.containers=ContainerModule(self.creative);self.container_handle=self.server.install(self.containers)
        async def barrier(e):await e.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1]
        self.clients=[];self.seq=0
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.server.shutdown()
        self.assertFalse(self.module._items);self.assertFalse(self.module._viewers);self.assertEqual(self.module.reserved_count,0)
    async def client(self,name='Builder'):
        c=await RecordingClient.open(self.port);self.clients.append(c)
        await c.configure(name);await c.load();c.username=name;await c.barrier();return c
    def player(self,c):return next(p for i in self.server.instances.values() for p in i.players if p.username==c.username)
    def inv(self,c):return self.creative.inventories[self.player(c)]
    async def throw(self,c,status=4):
        self.seq+=1;start=len(c.packets)
        w=PacketWriter().write_varint(status);write_position(w,(0,0,0));w.write_byte(0).write_varint(self.seq)
        await c.send(PlayerDigging.ID,w.getvalue())
        await c.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==self.seq,start)
        return start
    async def click(self,c,slot,button=0,mode=0,window=0,state=None):
        start=len(c.packets);state=self.inv(c).state if state is None else state
        w=PacketWriter().write_varint(window).write_varint(state).write_short(slot).write_byte(button).write_varint(mode).write_varint(0).write_bool(False)
        await c.send(ContainerClick.ID,w.getvalue())
        body=await c.until('window_items',lambda b:PacketReader(b).read_varint()==window,start)
        await c.barrier();return contents(body)
    async def open_menu(self,c,container):
        start=len(c.packets);self.assertTrue(await self.containers.open(self.player(c),container))
        body=await c.until('window_items',lambda b:PacketReader(b).read_varint()!=0,start)
        return contents(body)
    async def test_held_single_and_stack_throw_spawn_metadata_for_both_clients(self):
        a=await self.client();b=await self.client('Viewer');start_b=len(b.packets)
        start=await self.throw(a)
        self.assertEqual(self.inv(a).held.count,63);self.assertEqual(len(self.module.items),1)
        item=self.module.items[0]
        body=await a.until('spawn_entity',start=start);self.assertEqual(spawn(body)['type'],71)
        self.assertEqual(metadata(await a.until('entity_metadata',start=start))[1][8],(7,ItemStack(1)))
        await b.until('spawn_entity',lambda body:spawn(body)['id']==item.entity_id,start_b)
        await self.throw(a,3)
        self.assertIsNone(self.inv(a).held)
        self.assertEqual(sum(i.stack.count for i in self.module.items),64)
    async def test_cancel_budget_and_stale_hook_do_not_delete_inventory(self):
        c=await self.client();old=self.inv(c).held
        remove=self.server.events.on(ItemDropEvent,lambda e:setattr(e,'cancelled',True))
        await self.throw(c);self.assertEqual(self.inv(c).held,old);self.assertFalse(self.module.items);remove()
        self.module.max_items=0;await self.throw(c);self.assertEqual(self.inv(c).held,old)
        self.module.max_items=10
        remove=self.server.events.on(ItemDropEvent,lambda e:setattr(e,'stacks',(ItemStack(2,64),)))
        await self.throw(c);self.assertEqual(self.inv(c).held,old)
        self.assertFalse(self.module.items);self.assertEqual(self.module.reserved_count,0);remove()
        async def stale(e):await asyncio.sleep(0);self.inv(c).slots[36]=ItemStack(2,3);self.inv(c).bump()
        self.server.events.on(ItemDropEvent,stale)
        await self.throw(c)
        self.assertEqual(self.inv(c).held,ItemStack(2,3));self.assertFalse(self.module.items);self.assertEqual(self.module.reserved_count,0)
    async def test_player_gui_drop_and_creative_outside_slot_create_entities(self):
        c=await self.client();await self.click(c,36,button=0,mode=4)
        self.assertEqual(self.inv(c).held.count,63);self.assertEqual(self.module.items[0].stack.count,1)
        await self.click(c,36);self.assertEqual(self.inv(c).cursor.count,63)
        await self.click(c,-999,button=1)
        self.assertEqual(self.inv(c).cursor.count,62);self.assertEqual(sum(i.stack.count for i in self.module.items),2)
        start=len(c.packets)
        w=PacketWriter().write_short(-1).write_varint(3).write_varint(2).write_varint(0).write_varint(0)
        await c.send(SetCreativeSlot.ID,w.getvalue());await c.until('spawn_entity',start=start);await c.barrier()
        self.assertIn(ItemStack(2,3),[i.stack for i in self.module.items])
    async def test_container_throw_and_overflow_close_preserve_total_items(self):
        c=await self.client();container=self.containers.create(1)
        await self.containers.set_item(container,0,ItemStack(2,7));window,state,items,cursor=await self.open_menu(c,container)
        await self.click(c,0,mode=4,window=window,state=state)
        self.assertEqual(container.get_item(0),ItemStack(2,6));self.assertEqual(self.module.items[0].stack,ItemStack(2))
        session=self.containers._sessions[self.player(c)]
        await self.click(c,0,window=window,state=session.state)
        self.inv(c).slots[9:45]=[ItemStack(1,64)]*36
        start=len(c.packets)
        await c.send(CloseContainer.ID,PacketWriter().write_varint(window).getvalue())
        await c.until('window_items',lambda b:PacketReader(b).read_varint()==0,start);await c.barrier()
        self.assertIsNone(self.inv(c).cursor)
        self.assertEqual(sum(i.stack.count for i in self.module.items),7)
    async def test_partial_pickup_updates_inventory_collect_count_and_metadata(self):
        c=await self.client();inv=self.inv(c);inv.slots[9:45]=[ItemStack(2,64)]*36;inv.slots[9]=ItemStack(1,60)
        item=await self.module.spawn(self.world,ItemStack(1,10),(.5,64.,.5),pickup_delay=0)
        await c.until('spawn_entity');start=len(c.packets)
        self.assertTrue(await self.module.pickup(self.player(c),item))
        body=await c.until('collect',start=start);r=PacketReader(body)
        self.assertEqual((r.read_varint(),r.read_varint(),r.read_varint()),(item.entity_id,self.player(c).entity_id,4))
        self.assertEqual(item.stack,ItemStack(1,6));self.assertEqual(inv.slots[9],ItemStack(1,64))
        await c.barrier()
        updates=[metadata(b) for name,b in c.packets[start:] if name=='entity_metadata']
        self.assertEqual(updates[-1][1][8],(7,ItemStack(1,6)))
    async def test_pickup_delay_full_inventory_and_cancelled_pickup(self):
        c=await self.client();item=await self.module.spawn(self.world,ItemStack(2,7),(.5,64.,.5))
        self.assertFalse(await self.module.pickup(self.player(c),item))
        self.clock.advance(.6)
        remove=self.server.events.on(ItemPickupEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.module.pickup(self.player(c),item));self.assertTrue(item.alive);remove()
        self.inv(c).slots[9:45]=[ItemStack(1,64)]*36
        self.assertFalse(await self.module.pickup(self.player(c),item));self.assertTrue(item.alive)
        self.inv(c).slots[9]=None;self.assertTrue(await self.module.pickup(self.player(c),item));self.assertFalse(item.alive)
    async def test_two_pickups_and_stale_inventory_hook_cannot_duplicate(self):
        a=await self.client();b=await self.client('Viewer')
        item=await self.module.spawn(self.world,ItemStack(2,7),(.5,64.,.5),pickup_delay=0)
        initial_a=sum(s.count for s in self.inv(a).slots if s and s.item_id==2)
        initial_b=sum(s.count for s in self.inv(b).slots if s and s.item_id==2)
        entered,resume=asyncio.Event(),asyncio.Event()
        async def wait(e):entered.set();await resume.wait()
        remove=self.server.events.on(ItemPickupEvent,wait)
        pending=asyncio.create_task(self.module.pickup(self.player(a),item))
        try:
            await asyncio.wait_for(entered.wait(),1)
            self.assertFalse(await self.module.pickup(self.player(b),item));resume.set();self.assertTrue(await pending)
        finally:
            resume.set();await asyncio.gather(pending,return_exceptions=True);remove()
        self.assertFalse(item.alive)
        self.assertEqual(sum(s.count for s in self.inv(a).slots if s and s.item_id==2)-initial_a,7)
        self.assertEqual(sum(s.count for s in self.inv(b).slots if s and s.item_id==2),initial_b)
        second=await self.module.spawn(self.world,ItemStack(2,3),(.5,64.,.5),pickup_delay=0)
        async def stale(e):await asyncio.sleep(0);self.inv(a).slots[9]=ItemStack(1);self.inv(a).bump()
        self.server.events.on(ItemPickupEvent,stale)
        self.assertFalse(await self.module.pickup(self.player(a),second));self.assertTrue(second.alive)
    async def test_collect_packet_precedes_removal_and_uninstall_cleans_viewers(self):
        c=await self.client();item=await self.module.spawn(self.world,ItemStack(2),(.5,64.,.5),pickup_delay=0)
        await c.until('spawn_entity');start=len(c.packets)
        self.assertTrue(await self.module.pickup(self.player(c),item));await c.barrier()
        names=[name for name,_ in c.packets[start:]]
        self.assertLess(names.index('collect'),names.index('entity_destroy'))
        item=await self.module.spawn(self.world,ItemStack(1),(2.,64.,.5),pickup_delay=20)
        start=len(c.packets)
        with self.assertRaises(RuntimeError):self.handle.uninstall()
        await self.handle.aclose();await c.until('entity_destroy',start=start)
        self.assertFalse(self.module.items);self.assertFalse(self.module._viewers)
        self.assertIsNone(self.creative._item_service)


    async def test_item_waits_for_chunk_ack_and_instance_isolation(self):
        from mcserver.protocol.packet_ids import PACKET_NAMES
        other=self.server.create_instance('other',PlatformGenerator(radius=32))
        self.server.events.on(PlayerLoginEvent,lambda e:setattr(e,'instance',other) if e.player.username=='Other' else None)
        b=await self.client('Other')
        c=await RecordingClient.open(self.port);self.clients.append(c);c.username='Pending';await c.configure('Pending')
        while True:
            pid,r=await c.recv();name=PACKET_NAMES['play']['clientbound'].get(pid)
            if name=='position':await c.send(0,PacketWriter().write_varint(r.read_varint()).getvalue())
            if name=='chunk_batch_finished':self.assertEqual(r.read_varint(),16);break
        item=await self.module.spawn(self.world,ItemStack(2),(.5,64.,.5),pickup_delay=20)
        await c.barrier();await b.barrier()
        self.assertFalse(any(name=='spawn_entity' for name,_ in c.packets))
        self.assertFalse(any(name=='spawn_entity' for name,_ in b.packets))
        await c.ack();await c.load(9);await c.barrier()
        self.assertEqual(sum(name=='spawn_entity' and spawn(body)['id']==item.entity_id for name,body in c.packets),1)
    async def test_visibility_cap_selects_nearest_and_teleport_updates_velocity(self):
        c=await self.client();self.module.max_visible=1
        one=await self.module.spawn(self.world,ItemStack(2),(3.,64.,.5),pickup_delay=20)
        two=await self.module.spawn(self.world,ItemStack(3),(4.,64.,.5),pickup_delay=20)
        await c.barrier();self.assertEqual(set(self.module._viewers[self.player(c)].seen),{one.entity_id})
        await self.player(c).teleport(4.5,64.,.5)
        await c.barrier();self.assertEqual(set(self.module._viewers[self.player(c)].seen),{two.entity_id})
        self.module.max_visible=10
        await self.module.refresh();start=len(c.packets)
        await self.module.teleport(one,(20.,64.,.5),(.2,.1,0.))
        body=await c.until('sync_entity_position',lambda b:PacketReader(b).read_varint()==one.entity_id,start)
        r=PacketReader(body);r.read_varint()
        self.assertEqual(tuple(r.read_double() for _ in range(6)),(20.,64.,.5,.2,.1,0.))
    async def test_pickup_updates_open_container_player_slots(self):
        c=await self.client();container=self.containers.create(1);window,state,_,_=await self.open_menu(c,container)
        item=await self.module.spawn(self.world,ItemStack(2,7),(.5,64.,.5),pickup_delay=0);start=len(c.packets)
        self.assertTrue(await self.module.pickup(self.player(c),item))
        body=await c.until('window_items',lambda b:PacketReader(b).read_varint()==window,start)
        result=contents(body);self.assertIn(ItemStack(2,7),result[2][9:])
    async def test_close_drop_stale_hook_preserves_new_inventory_and_old_cursor(self):
        c=await self.client();inv=self.inv(c);inv.slots[9:45]=[ItemStack(1,64)]*36;inv.cursor=ItemStack(2,7)
        async def stale(e):await asyncio.sleep(0);inv.slots[9]=ItemStack(3,4);inv.bump()
        self.server.events.on(ItemDropEvent,stale)
        start=len(c.packets);await c.send(CloseContainer.ID,PacketWriter().write_varint(0).getvalue())
        await c.until('window_items',start=start);await c.barrier()
        self.assertEqual(inv.slots[9],ItemStack(3,4));self.assertEqual(inv.cursor,ItemStack(2,7))
        self.assertFalse(self.module.items);self.assertEqual(self.module.reserved_count,0)
    async def test_bucket_overflow_spawn_and_budget_failure_leave_world_consistent(self):
        c=await self.client();inv=self.inv(c);inv.slots[9:45]=[ItemStack(1,64)]*36
        data=self.containers.data;inv.slots[36]=ItemStack(data.items['bucket'])
        self.world.set_block(0,65,3,86,fluid=True);self.world.set_block(0,65,4,1)
        async def use():
            self.seq+=1;start=len(c.packets)
            w=PacketWriter().write_varint(0).write_varint(self.seq).write_float(0.).write_float(0.)
            await c.send(UseItem.ID,w.getvalue());await c.until('acknowledge_player_digging',start=start)
        await use();self.assertEqual(self.world.get_block(0,65,3),0)
        self.assertEqual(self.module.items[0].stack,ItemStack(data.items['water_bucket']))
        await self.module.remove(self.module.items[0]);self.module.max_items=0
        self.world.set_block(0,65,3,86,fluid=True)
        await use();self.assertEqual(self.world.get_block(0,65,3),86);self.assertFalse(self.module.items)
    async def test_without_item_service_throw_is_corrected_not_discarded(self):
        c=await self.client();old=self.inv(c).held
        await self.handle.aclose();await self.throw(c)
        self.assertEqual(self.inv(c).held,old)
    async def test_slow_item_viewer_is_closed_without_blocking_good_viewer(self):
        a=await self.client();b=await self.client('Slow');self.module.write_timeout=.01
        slow=self.player(b)
        async def blocked():await asyncio.sleep(.2)
        with patch.object(slow.connection.writer,'drain',blocked):
            item=await self.module.spawn(self.world,ItemStack(2),(3.,64.,.5),pickup_delay=20)
        await a.until('spawn_entity');await a.barrier()
        self.assertTrue(slow.connection.closing);self.assertFalse(self.player(a).connection.closing)
        self.assertTrue(item.alive)
    async def test_real_timer_expires_last_entity_and_stops_worker(self):
        import time
        c=await self.client();self.module.clock=time.monotonic;self.module.auto_tick=True
        item=await self.module.spawn(self.world,ItemStack(2),(3.,64.,.5),pickup_delay=20,lifetime=.05)
        await c.until('spawn_entity');worker=self.module._worker
        await c.until('entity_destroy')
        if worker is not None:await asyncio.wait_for(asyncio.shield(worker),1)
        self.assertFalse(item.alive);self.assertIsNone(self.module._worker);self.assertIsNone(self.module._timer)


    async def test_uninstall_during_spawn_drain_removes_possible_client_entity(self):
        c=await self.client();self.module.auto_tick=True
        writer=self.player(c).connection.writer;original=writer.drain;calls=0;entered=asyncio.Event()
        async def drain():
            nonlocal calls
            calls+=1
            if calls==1:entered.set();await asyncio.Event().wait()
            else:await original()
        with patch.object(writer,'drain',drain):
            with self.module.reserve(self.world,((ItemStack(2),(3.,64.,.5),(0.,0.,0.)),),pickup_delay=20) as batch:
                item=batch.commit()[0]
            await asyncio.wait_for(entered.wait(),1)
            await c.until('spawn_entity');start=len(c.packets)
            await self.handle.aclose()
            body=await c.until('entity_destroy',start=start);r=PacketReader(body)
            self.assertEqual((r.read_varint(),r.read_varint()),(1,item.entity_id))
        self.assertFalse(self.module._viewers);self.assertFalse(self.module.items)
        self.assertFalse(self.player(c).connection.closing)


    async def test_cancelled_pickup_publish_is_resynced_during_teardown(self):
        c=await self.client();item=await self.module.spawn(self.world,ItemStack(2,7),(.5,64.,.5),pickup_delay=.1)
        await c.until('spawn_entity');start=len(c.packets)
        connection=self.player(c).connection;original=type(connection).send;entered=asyncio.Event()
        async def send(target,packet):
            await original(target,packet)
            if target is connection and isinstance(packet,CollectItem):entered.set();await asyncio.Event().wait()
        self.clock.advance(.2);self.module.auto_tick=True
        with patch.object(type(connection),'send',send):
            self.module._ensure_worker();await asyncio.wait_for(entered.wait(),1)
            await self.handle.aclose()
        body=await c.until('window_items',lambda b:PacketReader(b).read_varint()==0,start)
        self.assertIn(ItemStack(2,7),contents(body)[2])
        await c.barrier()
        self.assertEqual(sum(name=='collect' for name,_ in c.packets[start:]),1)
        self.assertFalse(self.module._pending_inventory);self.assertFalse(item.alive)

    async def test_disconnect_releases_cancelled_pickup_inventory_retry(self):
        c=await self.client();player=self.player(c)
        item=await self.module.spawn(self.world,ItemStack(2,7),(.5,64.,.5),pickup_delay=.1)
        await c.until('spawn_entity')
        connection=player.connection;original=type(connection).send;entered=asyncio.Event()
        async def send(target,packet):
            await original(target,packet)
            if target is connection and isinstance(packet,CollectItem):entered.set();await asyncio.Event().wait()
        self.clock.advance(.2)
        with patch.object(type(connection),'send',send):
            task=asyncio.create_task(self.module.pickup(player,item))
            await asyncio.wait_for(entered.wait(),1);task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        self.assertIn(player,self.module._pending_inventory)
        left=asyncio.Event()
        self.server.events.on(PlayerLeaveEvent,lambda e:left.set() if e.player is player else None)
        await c.close();await asyncio.wait_for(left.wait(),1)
        self.assertNotIn(player,self.module._pending_inventory)
        self.assertNotIn(player,self.module._viewers)


    async def anchor_container(self,c):
        from mcserver.protocol.packets.gameplay import UseItemOn
        self.world.set_block(2,64,0,self.containers.data.by_name['barrel'].default)
        self.seq+=1;start=len(c.packets)
        w=PacketWriter().write_varint(0);write_position(w,(2,64,0))
        w.write_varint(1).write_float(.5).write_float(1.).write_float(.5).write_bool(False).write_bool(False).write_varint(self.seq)
        await c.send(UseItemOn.ID,w.getvalue());await c.until('acknowledge_player_digging',start=start)
        container=self.containers._sessions[self.player(c)].container
        await self.containers.set_item(container,0,ItemStack(2,7))
        await self.containers.set_item(container,1,ItemStack(3,4))
        return container
    async def break_container(self,c):
        self.seq+=1;start=len(c.packets)
        w=PacketWriter().write_varint(0);write_position(w,(2,64,0));w.write_byte(1).write_varint(self.seq)
        await c.send(PlayerDigging.ID,w.getvalue())
        await c.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==self.seq,start)
        return start
    async def test_filled_container_break_drops_contents_atomically_in_both_rule_modes(self):
        a=await self.client();b=await self.client('Breaker')
        for lean in (False,True):
            if lean:self.creative.rules=None
            container=await self.anchor_container(a);start=len(a.packets);previous=len(self.module.items)
            await self.break_container(b)
            await a.until('close_window',start=start);await a.barrier()
            self.assertEqual(self.world.get_block(2,64,0),0)
            self.assertEqual(len(self.module.items),previous+2)
            self.assertEqual(container.items,(None,)*27)
            self.assertNotIn(container,self.containers._containers)
            fresh=self.module.items[-2:]
            self.assertEqual([i.stack for i in fresh],[ItemStack(2,7),ItemStack(3,4)])
            self.assertTrue(all(i.position==(2.5,64.5,.5) for i in fresh))
            await self.break_container(b);self.assertEqual(len(self.module.items),previous+2)
    async def test_filled_container_capacity_and_drop_cancel_preserve_block_and_contents(self):
        a=await self.client();b=await self.client('Breaker');container=await self.anchor_container(a)
        self.module.max_items=1
        await self.break_container(b)
        self.assertEqual(self.containers.data.block(self.world.get_block(2,64,0)).name,'barrel')
        self.assertEqual(container.get_item(0),ItemStack(2,7));self.assertFalse(self.module.items)
        self.assertIn(self.player(a),self.containers._sessions)
        self.module.max_items=10
        self.server.events.on(ItemDropEvent,lambda e:setattr(e,'cancelled',True) if e.reason=='container_break' else None)
        await self.break_container(b)
        self.assertEqual(container.get_item(1),ItemStack(3,4));self.assertFalse(self.module.items)
        self.assertEqual(self.module.reserved_count,0)
    async def test_container_content_changed_after_effect_prepare_rejects_old_plan(self):
        a=await self.client();b=await self.client('Breaker');container=await self.anchor_container(a)
        async def stale(event):
            if event.action=='break':await self.containers.set_item(container,0,ItemStack(4,2))
        self.server.events.on(BlockInteractEvent,stale)
        await self.break_container(b)
        self.assertEqual(container.get_item(0),ItemStack(4,2))
        self.assertEqual(self.containers.data.block(self.world.get_block(2,64,0)).name,'barrel')
        self.assertFalse(self.module.items);self.assertEqual(self.module.reserved_count,0)
    async def test_late_block_cancellation_releases_prepared_container_reservations(self):
        a=await self.client();b=await self.client('Breaker');container=await self.anchor_container(a)
        self.server.events.on(BlockInteractEvent,lambda event:setattr(event,'cancelled',True))
        await self.break_container(b)
        self.assertEqual(container.get_item(0),ItemStack(2,7))
        self.assertEqual(self.containers.data.block(self.world.get_block(2,64,0)).name,'barrel')
        self.assertFalse(self.module.items);self.assertEqual(self.module.reserved_count,0)


if __name__=='__main__':unittest.main()
