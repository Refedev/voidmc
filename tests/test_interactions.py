import asyncio
import math
import struct
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from mcserver import Server,ServerConfig,PlatformGenerator,BlockPlaceEvent,BlockInteractEvent,CommandEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import BlockInteractionRules,PlanRejected
from mcserver.modules.creative import CreativeModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import (SectionBlocksUpdate,SetCreativeSlot,UseItemOn,UseItem,PlayerDigging,PlayerInput)
from test_visibility import RecordingClient


def parse_changes(packets):
    changes={}
    for name,body in packets:
        r=PacketReader(body)
        if name=='block_change':
            raw=r.read_long()&((1<<64)-1)
            x,z,y=raw>>38,(raw>>12)&0x3ffffff,raw&4095
            x=x-(1<<26) if x&(1<<25) else x;z=z-(1<<26) if z&(1<<25) else z;y=y-4096 if y&2048 else y
            changes[(x,y,z)]=r.read_varint()
        elif name=='multi_block_change':
            raw=r.read_long()&((1<<64)-1)
            cx,cz,sy=raw>>42,(raw>>20)&0x3fffff,raw&0xfffff
            cx=cx-(1<<22) if cx&(1<<21) else cx;cz=cz-(1<<22) if cz&(1<<21) else cz;sy=sy-(1<<20) if sy&(1<<19) else sy
            for _ in range(r.read_varint()):
                value=r.read_varlong()
                x,z,y=(value>>8)&15,(value>>4)&15,value&15
                changes[(cx*16+x,sy*16+y,cz*16+z)]=value>>12
        else:continue
        if r.remaining():raise AssertionError('block update trailing bytes')
    return changes


class InteractionDataTests(unittest.TestCase):
    def test_fixed_26_1_states_and_property_validation(self):
        data=interaction_data()
        self.assertEqual(data.by_name['oak_door'].default,5666)
        self.assertEqual(data.with_properties(5666,half='upper'),5658)
        self.assertEqual(data.properties(13333),{'type':'bottom','waterlogged':False})
        self.assertEqual(data.with_properties(13333,waterlogged=True),13332)
        self.assertEqual(data.with_properties(13333,type='double'),13335)
        self.assertEqual(data.with_properties(13333,type='top'),13331)
        with self.assertRaises(ValueError):data.with_properties(13333,waterlogged=1)
        with self.assertRaises(ValueError):data.with_properties(13333,axis='x')
        with self.assertRaises(ValueError):data.with_properties(13333,type='sideways')

    def test_slab_support_faces_and_collision_are_not_full_voxels(self):
        data=interaction_data()
        self.assertFalse(data.supports(13333,1));self.assertTrue(data.supports(13333,0))
        self.assertTrue(data.supports(13331,1));self.assertFalse(data.supports(13331,0))
        self.assertTrue(data.full_cube(13335));self.assertFalse(data.full_cube(13333))
        self.assertFalse(data.intersects(13333,(0,0,0),(.2,.75,.2,.8,1.75,.8)))
        self.assertTrue(data.intersects(13333,(0,0,0),(.2,.25,.2,.8,1.25,.8)))

    def test_section_update_signed_coordinates_and_highest_state(self):
        w=PacketWriter();SectionBlocksUpdate(-1,-4,-2,((15,0,14,29872),(0,15,0,0))).write(w)
        result=parse_changes([('multi_block_change',w.getvalue())])
        self.assertEqual(result,{(-1,-64,-18):29872,(-16,-49,-32):0})
        self.assertEqual(w.getvalue()[:8],struct.pack('>Q',((-1&0x3fffff)<<42)|((-2&0x3fffff)<<20)|(-4&0xfffff)))


class AtomicBlockTests(unittest.TestCase):
    def setUp(self):self.s=Server();self.i=self.s.create_instance('world')
    def test_cross_chunk_budget_failure_changes_neither_half(self):
        self.s.cfg.block_store_chunks=1
        with self.assertRaises(MemoryError):self.i.set_blocks(((15,64,0,1,False),(16,64,0,1,False)))
        self.assertEqual((self.i.get_block(15,64,0),self.i.get_block(16,64,0)),(0,0))
        self.assertEqual(self.i.modified_chunk_count,0)
    def test_invalid_later_change_and_stale_dependency_are_atomic(self):
        with self.assertRaises(ValueError):self.i.set_blocks(((0,0,0,1,False),(1,320,0,1,False)))
        self.assertEqual(self.i.get_block(0,0,0),0)
        self.i.set_block(1,0,0,2)
        self.assertFalse(self.i.set_blocks(((0,0,0,1,False),(1,0,0,1,False)),expected={(1,0,0):0}))
        self.assertEqual(self.i.get_block(0,0,0),0);self.assertEqual(self.i.get_block(1,0,0),2)
    def test_batch_limit_noop_and_last_duplicate(self):
        self.assertFalse(self.i.set_blocks(((0,0,0,0,False),)))
        self.assertEqual(self.i.modified_chunk_count,0)
        with self.assertRaises(ValueError):self.i.set_blocks((x,0,0,1,False) for x in range(65))
        self.assertEqual(self.i.modified_chunk_count,0)
        self.assertTrue(self.i.set_blocks(((0,0,0,1,False),(0,0,0,2,False))))
        self.assertEqual(self.i.get_block(0,0,0),2)
    def test_legacy_fluid_edit_failure_does_not_commit_dry_changes(self):
        data=self.i.encoder.encode_blocks(((0,-64,0,86),),fluid_counts={0:1})
        self.i.generator=SimpleNamespace(generate=lambda *args:data)
        with self.assertRaises(ValueError):self.i.set_blocks(((0,0,0,1,False),(0,-64,0,0,False)))
        self.assertEqual(self.i.get_block(0,0,0),0);self.assertEqual(self.i.get_block(0,-64,0),86)
        self.assertEqual(self.i.modified_chunk_count,0)


class BlockRuleTests(unittest.TestCase):
    def setUp(self):
        self.s=Server();self.i=self.s.create_instance('world',PlatformGenerator(radius=32))
        self.rules=BlockInteractionRules();self.d=self.rules.data
    def state(self,name,**props):return self.d.by_name[name].state(**props)
    def apply(self,plan):
        return self.i.set_blocks(((*pos,state,self.rules.basic.fluid(state)) for pos,state in plan.changes.items()),expected=plan.expected)
    def place(self,name,clicked=(2,63,0),face=1,cursor=(.5,1.,.5),yaw=0,pitch=0):
        return self.rules.place(self.i,clicked,face,cursor,yaw,pitch,self.d.by_name[name].default)
    def test_axes_cardinal_direction_and_half(self):
        self.i.set_block(2,66,0,1)
        for face,axis in ((0,'y'),(1,'y'),(2,'z'),(3,'z'),(4,'x'),(5,'x')):
            plan=self.place('oak_log',clicked=(2,66,0),face=face)
            self.assertEqual(self.d.properties(next(iter(plan.changes.values())))['axis'],axis)
        for yaw,facing in ((0,'north'),(90,'east'),(180,'south'),(270,'west')):
            plan=self.place('furnace',yaw=yaw)
            self.assertEqual(self.d.properties(plan.changes[(2,64,0)])['facing'],facing)
        plan=self.place('oak_stairs',yaw=0)
        self.assertEqual(plan.changes[(2,64,0)],3938)
    def test_slab_merge_in_place_and_wrong_side_does_not_merge(self):
        self.apply(self.place('oak_slab'))
        self.assertEqual(self.i.get_block(2,64,0),13333)
        plan=self.place('oak_slab',clicked=(2,64,0))
        self.assertEqual(plan.changes,{(2,64,0):13335});self.apply(plan)
        self.assertEqual(self.i.get_block(2,65,0),0)
        self.i.set_block(3,64,0,13333)
        with self.assertRaises(PlanRejected):self.place('oak_slab',clicked=(3,64,0),face=0)
        self.assertEqual(self.i.get_block(3,64,0),13333)
    def test_waterlogging_merge_and_break_preserve_26_1_counts(self):
        self.i.set_block(2,64,0,86,fluid=True)
        self.apply(self.place('oak_slab',clicked=(2,64,0)))
        self.assertEqual(self.i.get_block(2,64,0),13332)
        decoded=self.i.encoder.decode_chunk(self.i.chunk(0,0).section_data)
        self.assertEqual(sum(decoded._unknown_fluids.values()),1)
        self.apply(self.rules.break_block(self.i,(2,64,0)))
        self.assertEqual(self.i.get_block(2,64,0),86)
        self.apply(self.place('oak_slab',clicked=(2,64,0)))
        self.apply(self.place('oak_slab',clicked=(2,64,0)))
        self.assertEqual(self.i.get_block(2,64,0),13335)
        self.assertFalse(self.i.encoder.decode_chunk(self.i.chunk(0,0).section_data)._unknown_fluids)
    def test_stair_corner_updates_and_removal(self):
        self.i.set_block(3,64,3,self.state('oak_stairs',facing='north'))
        self.apply(self.place('oak_stairs',clicked=(3,63,2),yaw=90))
        self.assertEqual(self.d.properties(self.i.get_block(3,64,3))['shape'],'outer_left')
        self.apply(self.rules.break_block(self.i,(3,64,2)))
        self.assertEqual(self.d.properties(self.i.get_block(3,64,3))['shape'],'straight')
        self.apply(self.place('oak_stairs',clicked=(3,63,4),yaw=270))
        self.assertEqual(self.d.properties(self.i.get_block(3,64,3))['shape'],'inner_right')
    def test_door_pair_toggle_break_and_obstructed_head(self):
        plan=self.place('oak_door');self.apply(plan)
        self.assertEqual(self.d.properties(self.i.get_block(2,64,0))['half'],'lower')
        self.assertEqual(self.d.properties(self.i.get_block(2,65,0))['half'],'upper')
        self.apply(self.rules.interact(self.i,(2,65,0),0))
        self.assertTrue(all(self.d.properties(self.i.get_block(2,y,0))['open'] for y in (64,65)))
        self.apply(self.rules.break_block(self.i,(2,65,0)))
        self.assertEqual((self.i.get_block(2,64,0),self.i.get_block(2,65,0)),(0,0))
        self.i.set_block(2,65,0,1)
        with self.assertRaises(PlanRejected):self.place('oak_door')
        self.assertEqual(self.i.get_block(2,64,0),0)
    def test_door_support_uses_real_top_face_and_dimension_limit(self):
        self.i.set_block(2,63,0,13333)
        with self.assertRaises(PlanRejected):self.place('oak_door')
        self.i.set_block(2,63,0,13331)
        self.assertEqual(len(self.place('oak_door').changes),2)
        self.i.set_block(2,318,0,1)
        with self.assertRaises(PlanRejected):self.place('oak_door',clicked=(2,318,0))
    def test_bed_crosses_chunk_boundary_and_breaks_both_parts(self):
        plan=self.place('red_bed',clicked=(15,63,0),yaw=270)
        self.assertEqual(set(plan.changes),{(15,64,0),(16,64,0)})
        self.apply(plan)
        self.assertEqual(self.d.properties(self.i.get_block(15,64,0))['part'],'foot')
        self.assertEqual(self.d.properties(self.i.get_block(16,64,0))['part'],'head')
        self.apply(self.rules.break_block(self.i,(16,64,0)))
        self.assertEqual((self.i.get_block(15,64,0),self.i.get_block(16,64,0)),(0,0))
    def test_lever_and_torch_lose_support_and_trapdoor_preserves_water(self):
        self.apply(self.place('lever'))
        self.apply(self.rules.interact(self.i,(2,64,0),0))
        self.assertTrue(self.d.properties(self.i.get_block(2,64,0))['powered'])
        self.apply(self.rules.break_block(self.i,(2,63,0)))
        self.assertEqual(self.i.get_block(2,64,0),0)
        self.apply(self.place('torch',clicked=(3,63,0)))
        self.apply(self.rules.break_block(self.i,(3,63,0)))
        self.assertEqual(self.i.get_block(3,64,0),0)
        self.i.set_block(4,64,0,86,fluid=True)
        self.apply(self.place('oak_trapdoor',clicked=(4,64,0)))
        self.apply(self.rules.interact(self.i,(4,64,0),0))
        props=self.d.properties(self.i.get_block(4,64,0));self.assertTrue(props['open']);self.assertTrue(props['waterlogged'])
    def test_wall_torch_and_double_door_hinges(self):
        self.i.set_block(2,64,0,1)
        plan=self.place('torch',clicked=(2,64,0),face=5)
        state=plan.changes[(3,64,0)]
        self.assertEqual(self.d.block(state).name,'wall_torch');self.assertEqual(self.d.properties(state)['facing'],'east')
        self.apply(self.place('oak_door',clicked=(6,63,0)))
        self.apply(self.place('oak_door',clicked=(5,63,0)))
        self.assertEqual(self.d.properties(self.i.get_block(6,64,0))['hinge'],'left')
        self.assertEqual(self.d.properties(self.i.get_block(5,64,0))['hinge'],'right')
    def test_snow_stacks_without_resetting_eight_layers(self):
        self.i.set_block(2,64,0,self.state('snow',layers=7))
        self.apply(self.place('snow',clicked=(2,64,0)))
        self.assertEqual(self.d.properties(self.i.get_block(2,64,0))['layers'],8)
        self.apply(self.place('snow',clicked=(2,64,0)))
        self.assertEqual(self.d.properties(self.i.get_block(2,64,0))['layers'],8)
        self.assertEqual(self.d.properties(self.i.get_block(2,65,0))['layers'],1)

    def bucket(self,kind='bucket',origin=(2.5,65.62,.5),yaw=0,pitch=0):
        return self.rules.bucket(self.i,origin,yaw,pitch,self.d.items[kind],6.,lambda *args:True)
    def test_bucket_source_pickup_and_wall_occlusion(self):
        self.i.set_block(2,65,3,86,fluid=True)
        plan=self.bucket();self.assertEqual(plan.give_item,1014);self.apply(plan)
        self.assertEqual(self.i.get_block(2,65,3),0)
        self.i.set_block(2,65,3,86,fluid=True);self.i.set_block(2,65,2,1)
        self.assertIsNone(self.bucket());self.assertEqual(self.i.get_block(2,65,3),86)
    def test_bucket_uses_fence_outline_instead_of_collision_height(self):
        self.i.set_block(2,65,3,86,fluid=True)
        self.i.set_block(2,64,2,self.state('oak_fence'))
        self.assertEqual(self.bucket(origin=(2.5,65.27,.5)).intent,((2,65,3),))
        self.i.set_block(2,64,3,86,fluid=True)
        self.assertIsNone(self.bucket(origin=(2.5,64.27,.5)))
    def test_bucket_pour_then_waterlog_and_drain_slab(self):
        self.i.set_block(2,65,3,1)
        self.apply(self.bucket('water_bucket'))
        self.assertEqual(self.i.get_block(2,65,2),86)
        self.i.set_block(2,65,2,13333)
        self.apply(self.bucket('water_bucket',origin=(2.5,65.27,.5)))
        self.assertEqual(self.i.get_block(2,65,2),13332)
        self.apply(self.bucket(origin=(2.5,65.27,.5)))
        self.assertEqual(self.i.get_block(2,65,2),13333)
    def test_bucket_flowing_fluid_is_not_a_source_and_negative_rays_work(self):
        self.i.set_block(2,65,3,87,fluid=True)
        self.assertIsNone(self.bucket())
        self.i.set_block(-3,65,-3,102,fluid=True)
        plan=self.bucket(origin=(-2.5,65.62,-.5),yaw=180)
        self.assertEqual(plan.give_item,1015);self.apply(plan)
        self.assertEqual(self.i.get_block(-3,65,-3),0)
    def test_bucket_down_ray_powder_snow_and_unconfirmed_view(self):
        self.i.set_block(2,64,0,self.state('powder_snow'))
        plan=self.bucket(pitch=90);self.assertEqual(plan.give_item,self.d.items['powder_snow_bucket'])
        self.assertIsNone(self.rules.bucket(self.i,(2.5,65.62,.5),0,90,self.d.items['bucket'],6.,lambda *args:False))
        self.assertIsNone(self.bucket(pitch=math.nan))


class InteractionNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.i=self.s.create_instance('world',PlatformGenerator(radius=32));self.s.default_instance=self.i
        self.module=CreativeModule();self.handle=self.s.install(self.module);self.d=self.module.rules.data
        async def barrier(e):await e.player.send_message('barrier')
        self.s.events.on(CommandEvent,barrier)
        listener=await self.s.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[];self.seq=0
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.s.shutdown()
    async def client(self,name='Builder'):
        c=await RecordingClient.open(self.port);self.clients.append(c)
        await c.configure(name);await c.load();return c
    def player(self,name='Builder'):return next(p for p in self.i.players if p.username==name)
    async def item(self,c,name,slot=36):
        if name in self.d.items:item=self.d.items[name]
        else:item=self.module.data.item_for_state(self.d.by_name[name].default)
        start=len(c.packets)
        w=PacketWriter().write_short(slot).write_varint(1).write_varint(item).write_varint(0).write_varint(0)
        await c.send(SetCreativeSlot.ID,w.getvalue());await c.until('set_slot',start=start)
    async def place(self,c,pos=(2,63,0),face=1,cursor=(.5,1.,.5),hand=0):
        from mcserver.protocol.packets.gameplay import write_position
        start=len(c.packets);self.seq+=1
        w=PacketWriter().write_varint(hand);write_position(w,pos)
        w.write_varint(face)
        for v in cursor:w.write_float(v)
        w.write_bool(False).write_bool(False).write_varint(self.seq)
        await c.send(UseItemOn.ID,w.getvalue())
        await c.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==self.seq,start)
        return parse_changes(c.packets[start:])
    async def use(self,c,yaw=0,pitch=0,hand=0):
        start=len(c.packets);self.seq+=1
        w=PacketWriter().write_varint(hand).write_varint(self.seq).write_float(yaw).write_float(pitch)
        await c.send(UseItem.ID,w.getvalue());await c.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==self.seq,start)
        return parse_changes(c.packets[start:])
    async def test_door_pair_uses_section_packet_and_observer_gets_both(self):
        a=await self.client();b=await self.client('Viewer');await self.item(a,'oak_door')
        changes=await self.place(a)
        self.assertEqual(set(changes),{(2,64,0),(2,65,0)})
        self.assertTrue(any(name=='multi_block_change' for name,_ in a.packets))
        await b.barrier();observed=parse_changes(b.packets)
        self.assertEqual({p:observed[p] for p in changes},changes)
        await self.place(a,pos=(2,64,0))
        self.assertTrue(all(self.d.properties(self.i.get_block(2,y,0))['open'] for y in (64,65)))
    async def test_cancelled_upper_half_and_stale_callback_have_no_partial_write(self):
        c=await self.client();await self.item(c,'oak_door')
        remove=self.s.events.on(BlockPlaceEvent,lambda e:setattr(e,'cancelled',True) if e.position==(2,65,0) else None)
        changes=await self.place(c)
        self.assertEqual((self.i.get_block(2,64,0),self.i.get_block(2,65,0)),(0,0))
        self.assertEqual(changes[(2,64,0)],0);remove()
        async def competing(e):
            if e.position==(2,64,0):await asyncio.sleep(0);self.i.set_block(2,65,0,1)
        self.s.events.on(BlockPlaceEvent,competing)
        changes=await self.place(c)
        self.assertEqual((self.i.get_block(2,64,0),self.i.get_block(2,65,0)),(0,1))
        self.assertEqual(changes[(2,64,0)],0);self.assertEqual(changes[(2,65,0)],1)
    async def test_bed_cross_chunk_budget_and_upper_world_limit(self):
        c=await self.client();await self.item(c,'red_bed')
        await self.player().teleport(13.5,64.,.5,yaw=270)
        start=len(c.packets);r=PacketReader(await c.until('position',start=start));await c.send(0,PacketWriter().write_varint(r.read_varint()).getvalue())
        self.s.cfg.block_store_chunks=1
        await self.place(c,pos=(15,63,0))
        self.assertEqual((self.i.get_block(15,64,0),self.i.get_block(16,64,0)),(0,0))
        self.s.cfg.block_store_chunks=2
        await self.place(c,pos=(15,63,0))
        self.assertEqual(self.d.properties(self.i.get_block(16,64,0))['part'],'head')
    async def test_shape_collision_allows_slab_below_feet_but_blocks_solid_cube(self):
        c=await self.client();await self.item(c,'oak_slab')
        await self.player().teleport(2.5,64.75,.5)
        start=len(c.packets);r=PacketReader(await c.until('position',start=start));await c.send(0,PacketWriter().write_varint(r.read_varint()).getvalue())
        await self.place(c)
        self.assertEqual(self.i.get_block(2,64,0),13333)
        await self.item(c,'stone');await self.place(c,pos=(2,64,0))
        self.assertEqual(self.i.get_block(2,65,0),0)
    async def test_sneak_places_against_door_instead_of_toggling_it(self):
        c=await self.client();await self.item(c,'oak_door');await self.place(c)
        await self.item(c,'stone');await c.send(PlayerInput.ID,b'\x20')
        await self.place(c,pos=(2,64,0),face=5,cursor=(1.,.25,.5))
        self.assertFalse(self.d.properties(self.i.get_block(2,64,0))['open'])
        self.assertEqual(self.i.get_block(3,64,0),1)
    async def test_bucket_pickup_pour_inventory_and_fluid_count(self):
        self.i.set_block(0,65,3,86,fluid=True);self.i.set_block(0,65,4,1)
        c=await self.client();await self.item(c,'bucket')
        self.assertEqual(await self.use(c),{(0,65,3):0})
        inv=self.module.inventories[self.player()]
        self.assertEqual(inv.held.item_id,self.d.items['bucket'])
        self.assertTrue(any(stack and stack.item_id==self.d.items['water_bucket'] for stack in inv.slots))
        await self.item(c,'water_bucket')
        self.assertEqual(await self.use(c),{(0,65,3):86})
        self.assertEqual(inv.held.item_id,self.d.items['water_bucket'])
        decoded=self.i.encoder.decode_chunk(self.i.chunk(0,0).section_data)
        self.assertEqual(sum(decoded._unknown_fluids.values()),1)
    async def test_bucket_cancellation_and_wall_blocking_do_not_change_world(self):
        self.i.set_block(0,65,3,86,fluid=True)
        c=await self.client();await self.item(c,'bucket')
        remove=self.s.events.on(BlockInteractEvent,lambda e:setattr(e,'cancelled',True) if e.action=='bucket_fill' else None)
        await self.use(c);self.assertEqual(self.i.get_block(0,65,3),86);remove()
        self.i.set_block(0,65,2,1)
        await self.use(c);self.assertEqual(self.i.get_block(0,65,3),86)
        inv=self.module.inventories[self.player()]
        self.assertFalse(any(s and s.item_id==self.d.items['water_bucket'] for s in inv.slots))
    async def test_lava_powder_snow_and_offhand_bucket(self):
        c=await self.client()
        for kind in ('lava','powder_snow'):
            state=self.d.by_name[kind].default
            self.i.set_block(0,65,3,state,fluid=self.module.data.fluid(state))
            await self.item(c,'bucket',slot=45)
            await self.use(c,hand=1)
            self.assertEqual(self.i.get_block(0,65,3),0)
            self.assertTrue(any(s and s.item_id==self.d.items[kind+'_bucket'] for s in self.module.inventories[self.player()].slots))


    async def test_rule_budget_rejection_acknowledges_without_disconnect(self):
        c=await self.client()
        with patch.object(self.module.rules,'interact',side_effect=PlanRejected('bounded work')):
            await self.place(c)
        await c.barrier()
        self.assertFalse(self.player().connection.closing)
        self.assertEqual(self.i.get_block(2,64,0),0)

    async def test_place_hook_override_does_not_leave_orphaned_door_half(self):
        c=await self.client();await self.item(c,'oak_door')
        self.s.events.on(BlockPlaceEvent,lambda e:setattr(e,'state',1) if e.position==(2,64,0) else None)
        changes=await self.place(c)
        self.assertEqual((self.i.get_block(2,64,0),self.i.get_block(2,65,0)),(1,0))
        self.assertEqual(changes[(2,65,0)],0)

    async def test_uninstall_during_interaction_hook_cannot_commit_pending_plan(self):
        c=await self.client();await self.item(c,'oak_door')
        self.s.events.on(BlockInteractEvent,lambda event:self.handle.uninstall())
        await self.place(c)
        self.assertEqual((self.i.get_block(2,64,0),self.i.get_block(2,65,0)),(0,0))
        self.assertFalse(self.module.inventories)
        await c.barrier()
